"""Read-only EU 113 probe for the locked production plan. No bot changes."""

import json
import os
import re

from fly_production_once import APP, api

# Avoid loading either large feed into memory. No response text or credentials
# leave the guest. Read only the prefix up to the first listing.
GUEST = r"""
import asyncio, json, os, re, shutil
from email.utils import parsedate_to_datetime

async def inspect_feed(session, suffix, key, out):
    url="https://eu.api.blizzard.com/data/wow/ruleset/1/auctions/113"+suffix
    params={"namespace":"dynamic-forever-eu","locale":"en_GB"}
    async with session.get(url,params=params,allow_redirects=False) as r:
        out[key+"_http"]=r.status
        if r.status!=200:
            return
        modified=r.headers.get("Last-Modified")
        if modified:
            out[key+"_utc_epoch"]=int(parsedate_to_datetime(modified).timestamp())
        data=b""
        async for block in r.content.iter_chunked(8192):
            data+=block
            m=re.search(rb'"auctions"\s*:\s*\[\s*',data)
            if m:
                try:
                    row,_=json.JSONDecoder().raw_decode(data[m.end():].decode("utf-8","replace"))
                except ValueError:
                    pass
                else:
                    out[key+"_schema"]=int(all(type(x) is int and x>0 for x in
                        (row.get("id"),row.get("item",{}).get("id"),row.get("quantity"))))
                    out[key+"_price"]=int("unit_price" in row if suffix else "buyout" in row or "bid" in row)
                    break
            if len(data)>=131072:
                break
    if modified:
        async with session.get(url,params=params,headers={"If-Modified-Since":modified},allow_redirects=False) as r:
            out[key+"_conditional"]=r.status

async def check(out):
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=7)) as s:
        auth=aiohttp.BasicAuth(os.environ["BLIZZARD_CLIENT_ID"],os.environ["BLIZZARD_CLIENT_SECRET"])
        async with s.post("https://oauth.battle.net/token",auth=auth,data={"grant_type":"client_credentials"},allow_redirects=False) as r:
            out["oauth"]=r.status
            if r.status!=200:
                return
            s.headers["Authorization"]="Bearer "+(await r.json())["access_token"]
        for suffix,key in (("","items"),("/commodities","commodities")):
            try:
                await inspect_feed(s,suffix,key,out)
            except Exception:
                out[key+"_error"]=1
            if out.get(key+"_http")==429 or out.get(key+"_conditional")==429:
                break

if os.environ.get("FLY_APP_NAME")!="hyped-diceman" or not os.path.ismount("/data"):
    raise SystemExit(1)
usage=shutil.disk_usage("/data")
out={"total_mib":usage.total//1048576,"free_mib":usage.free//1048576,"used_mib":usage.used//1048576}
try:
    asyncio.run(asyncio.wait_for(check(out),20))
except Exception:
    out["probe_error"]=1
print(json.dumps(out))
"""


def sanitized(result):
    if result.get("exit_code") != 0:
        raise RuntimeError("Guest check failed, output withheld")
    try:
        data = json.loads(result["stdout"])
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("Invalid guest metrics") from None
    fields = r"total_mib|used_mib|free_mib|oauth|probe_error|(?:items|commodities)_(?:http|utc_epoch|schema|price|conditional|error)"
    if (
        not isinstance(data, dict)
        or "free_mib" not in data
        or not all(
            re.fullmatch(fields, k) and type(v) is int and 0 <= v < 10**11
            for k, v in data.items()
        )
    ):
        raise RuntimeError("Unexpected guest metrics")
    return data


def run(machine, volume, inspect_live):
    mid = machine["id"]
    if not re.fullmatch("[a-zA-Z0-9]+", mid) or not machine.get("instance_id"):
        raise RuntimeError("Missing machine identity")
    result = api(
        "POST",
        f"/v1/apps/{APP}/machines/{mid}/exec",
        os.environ["FLY_API_TOKEN"],
        body={"command": ["python", "-B", "-c", GUEST], "timeout": 25},
        timeout=35,
    )
    current, live = inspect_live()
    if (
        current["id"] != volume["id"]
        or live["id"] != mid
        or live.get("instance_id") != machine["instance_id"]
    ):
        raise RuntimeError("Production changed during diagnostic")
    print("EU 113 read-only metrics", json.dumps(sanitized(result), sort_keys=True))
