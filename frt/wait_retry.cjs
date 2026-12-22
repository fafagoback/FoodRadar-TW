const fs = require('node:fs');
const { execFileSync } = require('node:child_process');

function writeOutput(key, value) {
  const out = process.env.GITHUB_OUTPUT;
  if (out) fs.appendFileSync(out, `${key}=${value}\n`, 'utf8');
}

function sleep(ms) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

function getArtifactClient() {
  try {
    const { DefaultArtifactClient } = require('./node_modules/@actions/artifact');
    return new DefaultArtifactClient();
  } catch {
    return null;
  }
}

async function hasMarkerRuntime(client, name) {
  try {
    const res = await client.getArtifact(name);
    return Boolean(res && res.artifact);
  } catch (e) {
    if (e && (e.name === 'ArtifactNotFoundError' || e.constructor?.name === 'ArtifactNotFoundError')) {
      return false;
    }
    return null;
  }
}

function hasMarkerRest(name) {
  try {
    const repo = process.env.GITHUB_REPOSITORY;
    const runId = process.env.GITHUB_RUN_ID;
    const out = execFileSync(
      'gh',
      ['api', `repos/${repo}/actions/runs/${runId}/artifacts?name=${name}`, '--jq', '[.artifacts[] | select(.expired == false)] | length'],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 30000 }
    ).trim();
    return /^[1-9][0-9]*$/.test(out);
  } catch {
    return false;
  }
}

function coordinatorCompleted(coordinator) {
  try {
    const repo = process.env.GITHUB_REPOSITORY;
    const runId = process.env.GITHUB_RUN_ID;
    const attempt = process.env.GITHUB_RUN_ATTEMPT || '1';
    const out = execFileSync(
      'gh',
      [
        'api',
        '--paginate',
        `repos/${repo}/actions/runs/${runId}/attempts/${attempt}/jobs?per_page=100`,
        '--jq',
        `[.jobs[] | select(.name | startswith("${coordinator}")) | .status] | if length > 0 and all(. == "completed") then "completed" else "active" end`
      ],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 30000 }
    ).trim();
    return out === 'completed';
  } catch {
    return false;
  }
}

async function main() {
  if (process.env.ATTEMPT_FAILED !== 'true') {
    writeOutput('retry', 'false');
    return;
  }
  console.log('::warning::工作機執行失敗；等待本輪接手決策。');
  const phase = process.env.PHASE || '';
  const attempt = process.env.GITHUB_RUN_ATTEMPT || '1';
  const wave = phase === 'crawl' ? (process.env.FR_CRAWL_WAVE || '0') : (process.env.FR_DB_WAVE || '0');
  const prefix = `fr-runner-pool-${phase}-a${attempt}-w${wave}`;
  let coordinator;
  if (phase === 'crawl') {
    coordinator = '爬蟲 工作池中央伺服器 00';
    if (wave === '1') coordinator = `接手 ${coordinator}`;
    else if (Number(wave) > 1) coordinator = `接手${wave} ${coordinator}`;
  } else {
    coordinator = 'DB 工作池中央伺服器 00';
    if (wave === '2') coordinator = `接手 ${coordinator}`;
    else if (Number(wave) > 2) coordinator = `接手${wave} ${coordinator}`;
  }

  const client = getArtifactClient();
  const checkMarker = async (label) => {
    const name = `${prefix}-${label}`;
    if (client) {
      const r = await hasMarkerRuntime(client, name);
      if (r !== null) return r;
    }
    return hasMarkerRest(name);
  };

  const deadline = Date.now() + 900_000;
  let iter = 0;
  while (true) {
    if (await checkMarker('drain') || await checkMarker('empty')) {
      writeOutput('retry', 'false');
      return;
    }
    if (await checkMarker('admitted')) {
      writeOutput('retry', 'true');
      return;
    }
    if (iter > 0 && iter % 3 === 0 && coordinatorCompleted(coordinator)) {
      writeOutput('retry', 'false');
      return;
    }
    if (Date.now() >= deadline) {
      writeOutput('retry', 'false');
      return;
    }
    iter += 1;
    await sleep(20_000 + Math.floor(Math.random() * 10_000));
  }
}

main().catch(err => {
  console.error(err?.message || String(err));
  writeOutput('retry', 'false');
  process.exitCode = 0;
});
