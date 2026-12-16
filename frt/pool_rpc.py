"""FRT pool transport constants. Publishable key is deliberately public.
Authorization is the GitHub-signed, short-lived OIDC token verified by SQL.
Never use service_role or a database password here.
"""
ENDPOINT = "https://unapiwajmgqqtdkixaab.supabase.co/rest/v1/rpc/frt_pool_rpc"
PUBLISHABLE_KEY = "sb_publishable_L09XC4Tekm6cZaPTTczm3g_Aap-SOSy"
PHASE = {
    "foodradar-tw:task-pool": "crawl",
    "foodradar:db-pool": "db",
    "foodradar-tw:task-pool-clear": "clear",
}
