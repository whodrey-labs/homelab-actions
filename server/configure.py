#!/usr/bin/env python3
import getpass, json, os, re, sys, tempfile
from pathlib import Path
path=Path("/etc/whodrey-deploy/config.json")
if os.geteuid()!=0: sys.exit("Run with sudo")
path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
old=json.loads(path.read_text()) if path.exists() else {}
print("Tokens are hidden while typing. Leave an existing setting blank to keep it.")
org=input("GitHub organization ["+old.get("organization","whodrey-labs")+"]: ").strip() or old.get("organization","whodrey-labs")
zone=input("Cloudflare zone ["+old.get("zone","whodrey.com")+"]: ").strip() or old.get("zone","whodrey.com")
gh=getpass.getpass("GitHub read-only token: ").strip() or old.get("github_token","")
cf=getpass.getpass("Cloudflare scoped token (optional for private apps): ").strip() or old.get("cloudflare_token","")
emails=input("Cloudflare Access allowed emails, comma separated (optional): ").strip()
emails=[x.strip() for x in emails.split(",") if x.strip()] if emails else old.get("access_emails",[])
if not re.fullmatch(r"[A-Za-z0-9-]+",org) or not re.fullmatch(r"[a-z0-9.-]+",zone): sys.exit("Invalid settings")
if any("@" not in e for e in emails): sys.exit("Invalid email")
fd,tmp=tempfile.mkstemp(dir=path.parent)
with os.fdopen(fd,"w") as f: json.dump(dict(organization=org,zone=zone,github_token=gh,cloudflare_token=cf,access_emails=emails),f,indent=2)
os.replace(tmp,path)
print("Saved owner-only configuration. No credentials printed.")

