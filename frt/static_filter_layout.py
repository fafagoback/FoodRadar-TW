"""Build final mobile filter markup without rewriting the page in the browser."""
from html.parser import HTMLParser
from html import escape
import re

VOID = set("area base br col embed hr img input link meta param source track wbr".split())

class LayoutParser(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.lines = [0]
        for m in re.finditer(r"\n", source):
            self.lines.append(m.end())
        self.stack = []
        self.nodes = []
    def source_position(self):
        line, col = self.getpos()
        return self.lines[line-1] + col
    def handle_starttag(self, tag, attrs):
        start = self.source_position()
        raw = self.get_starttag_text()
        node = dict(tag=tag, attrs=dict(attrs), start=start, open_end=start+len(raw),
                    end=start+len(raw), raw=raw, parent=self.stack[-1] if self.stack else None, children=[])
        self.nodes.append(node)
        if self.stack:
            self.stack[-1]["children"].append(node)
        if tag not in VOID:
            self.stack.append(node)
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.stack.pop()
    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i]["tag"]==tag:
                self.stack[i]["end"]=self.source.index(">",self.source_position())+1
                del self.stack[i:]
                break

def render_mobile_filter_layout(source):
    parser=LayoutParser(source)
    parser.feed(source)
    edits=[]
    def add_class(node, cls, node_id=None):
        raw=node["raw"]
        if re.search(r'\bclass="[^"]*"',raw):
            raw=re.sub(r'\bclass="([^"]*)"',lambda m:'class="'+m[1]+' '+cls+'"',raw,count=1)
        else:
            raw=raw[:-1]+' class="'+cls+'">'
        if node_id and not node["attrs"].get("id"):
            raw=raw[:-1]+' id="'+escape(node_id,quote=True)+'">'
        edits.append((node["start"],node["open_end"],raw))
    count=0
    for bar in parser.nodes:
        classes=set((bar["attrs"].get("class") or "").split())
        if not classes.intersection({"discount-filter-row","swiss-list-filters"}):
            continue
        tab=bar["parent"]
        while tab and "tab-content" not in (tab["attrs"].get("class") or "").split():
            tab=tab["parent"]
        if not tab:
            continue
        children=bar["children"]
        search=next((n for n in children if re.search(r'<input\b[^>]*id="[^"]+-search-input"',source[n["start"]:n["end"]])),None)
        if search is None:
            raise ValueError("Search field not found in "+str(tab["attrs"].get("id")))
        extra=[n for n in children if n is not search]
        ids=[n["attrs"].get("id") or tab["attrs"]["id"]+"-filter-"+str(i) for i,n in enumerate(extra)]
        add_class(bar,"frt-filter-bar")
        add_class(bar["parent"],"frt-filter-panel")
        add_class(search,"frt-filter-search")
        for n,node_id in zip(extra,ids):
            add_class(n,"frt-filter-extra",node_id)
        label="篩選" if tab["attrs"]["id"] in ("tab-discounts","tab-global-search") else "篩選與排序"
        button='<button type="button" class="frt-filter-toggle" aria-expanded="false" aria-controls="'+escape(" ".join(ids),quote=True)+'"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 6h18M3 12h18M3 18h18"/><circle cx="8" cy="6" r="2" fill="#047857"/><circle cx="15" cy="12" r="2" fill="#047857"/><circle cx="10" cy="18" r="2" fill="#047857"/></svg><span>'+label+'</span><span aria-hidden="true">⌄</span></button><div class="frt-filter-summary"></div>'
        edits.append((search["end"],search["end"],button))
        count+=1
    if count!=5:
        raise ValueError("Expected 5 filter bars, got "+str(count))
    for start,end,replacement in sorted(edits,reverse=True):
        source=source[:start]+replacement+source[end:]
    return source
