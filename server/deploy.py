#!/usr/bin/env python3
"""Opt-in deploy controller for trusted repositories in one GitHub organization."""
import argparse, base64, json, os, re, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path
import yaml

ROOT = Path("/var/lib/whodrey-deploy")
CONFIG = Path("/etc/whodrey-deploy/config.json")
MANIFEST = "whodrey.site.yml"
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
SAFE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "LANG": "C.UTF-8"}
class DeployError(Exception): pass
def ensure(ok, msg):
    if not ok: raise DeployError(msg)
def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w") as f: json.dump(value, f, indent=2)
    os.replace(tmp, path)
def load_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default
def command(args, cwd=None, extra=None, timeout=1800, capture=False):
    env = dict(SAFE_ENV)
    env.update(extra or {})
    result = subprocess.run(args, cwd=cwd, env=env, timeout=timeout, check=False,
                            stdout=subprocess.PIPE if capture else None, text=True)
    ensure(result.returncode == 0, f"{args[0]} {args[1]} exited {result.returncode}")
    return result.stdout.strip() if capture else ""
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None
OPENER = urllib.request.build_opener(NoRedirect)
def api(url, token, method="GET", data=None, absent=False):
    req = urllib.request.Request(url, method=method, headers={"Authorization":"Bearer "+token,
      "Accept":"application/json", "Content-Type":"application/json", "User-Agent":"whodrey-deploy/1",
      "X-GitHub-Api-Version":"2022-11-28"}, data=None if data is None else json.dumps(data).encode())
    try:
        with OPENER.open(req,timeout=30) as response: answer=json.load(response)
    except urllib.error.HTTPError as ex:
        if absent and ex.code == 404: return None
        raise DeployError(f"{method} {urllib.parse.urlsplit(url).path}: HTTP {ex.code}") from None
    if isinstance(answer,dict) and "success" in answer:
        ensure(answer["success"], f"Cloudflare rejected {method} {urllib.parse.urlsplit(url).path}")
        return answer["result"]
    return answer
def gh(config, path, absent=False):
    return api("https://api.github.com"+path,config["github_token"],absent=absent)
def cf(config,path,method="GET",data=None):
    ensure(config.get("cloudflare_token"),"Cloudflare token not configured")
    return api("https://api.cloudflare.com/client/v4"+path,config["cloudflare_token"],method,data)
def normalize_manifest(raw, zone):
    ensure(isinstance(raw,dict),"Manifest must be a mapping")
    if raw.get("enabled") is not True: return None
    fields={"enabled","name","hostname","type","container_port","host_port","service","access","compose_file","health_path"}
    ensure(not set(raw)-fields,"Unknown manifest option")
    ensure(raw.get("type","docker")=="docker","Only docker compose deployments are supported")
    name=raw.get("name")
    ensure(isinstance(name,str) and NAME.fullmatch(name),"name must be lowercase letters/numbers/hyphens")
    hostname=raw.get("hostname",name+"."+zone)
    ensure(isinstance(hostname,str) and hostname.endswith("."+zone) and NAME.fullmatch(hostname[:-(len(zone)+1)]),"Hostname must be one subdomain of configured zone")
    cp=raw.get("container_port",80)
    hp=raw.get("host_port")
    ensure(type(cp) is int and 1<=cp<=65535,"Invalid container_port")
    ensure(hp is None or type(hp) is int and 18000<=hp<=29999,"host_port must be 18000–29999")
    access=raw.get("access","private")
    ensure(access in ("private","public","protected"),"Invalid access")
    service=raw.get("service")
    ensure(service is None or isinstance(service,str) and re.fullmatch(r"[a-zA-Z0-9_-]+",service),"Invalid service")
    f=raw.get("compose_file")
    ensure(f is None or f in ("compose.yml","compose.yaml","compose.prod.yml","docker-compose.yml","docker-compose.yaml"),"Unsupported compose_file")
    health=raw.get("health_path","/")
    ensure(isinstance(health,str) and health.startswith("/") and not health.startswith("//") and not any(c in health for c in "\r\n "),"Invalid health_path")
    return dict(name=name,hostname=hostname,container_port=cp,host_port=hp,access=access,service=service,compose_file=f,health_path=health)
def local_path(root, value):
    ensure(isinstance(value,str) and value and not value.startswith(("/","~")) and "$" not in value and ":" not in value,"Only literal project-relative paths allowed")
    path=(root/value).resolve()
    ensure(path.is_relative_to(root.resolve()),"Path escapes repository")
    return path
def read_yaml(path):
    ensure(path.stat().st_size<1024*1024,"YAML file too large")
    return yaml.safe_load(path.read_text())
def prepare_compose(root, m, project, sha, port):
    filename=m["compose_file"] or next((x for x in ("compose.prod.yml","compose.yml","compose.yaml","docker-compose.yml","docker-compose.yaml") if (root/x).is_file()),None)
    ensure(filename,"No compose file found")
    c=read_yaml(local_path(root,filename))
    ensure(isinstance(c,dict) and not set(c)-{"name","version","services","volumes","networks"},"Unsupported top-level Compose options")
    services=c.get("services")
    ensure(isinstance(services,dict) and services,"No Compose services")
    # Only isolated, repository-local builds and ordinary app services. No host integration.
    allowed={"image","build","command","entrypoint","environment","env_file","ports","expose","volumes","depends_on","healthcheck","restart","networks","labels","working_dir","user","read_only","tmpfs","stop_grace_period","init","mem_limit","cpus","tty","stdin_open","logging","platform","pull_policy"}
    for n,s in services.items():
        ensure(isinstance(n,str) and re.fullmatch(r"[A-Za-z0-9_-]+",n) and isinstance(s,dict),"Invalid service")
        ensure(not set(s)-allowed,f"{n}: unsupported or unsafe service options: {', '.join(sorted(set(s)-allowed))}")
        if "build" in s:
            b=s["build"]
            if isinstance(b,str): b={"context":b}
            ensure(isinstance(b,dict) and not set(b)-{"context","dockerfile","args","target","cache_from","cache_to","labels","no_cache","pull","platforms"},"Unsupported build settings")
            ensure("cache_to" not in b,"Build cache export not allowed")
            context=local_path(root,b.get("context","."))
            ensure(context.is_dir(),"Build context absent")
            dockerfile=local_path(context,b.get("dockerfile","Dockerfile"))
            ensure(dockerfile.is_file(),"Dockerfile missing")
            b["context"]=str(context)
            b["dockerfile"]=str(dockerfile)
            s["build"]=b; s["image"]=f"{project}-{n.lower()}:{sha[:12]}"
        else:
            ensure(isinstance(s.get("image"),str) and s["image"],f"{n}: image/build missing")
        # Existing bind ports are deliberately replaced: no database/backend exposure to LAN.
        mounts=s.get("volumes",[])
        ensure(isinstance(mounts,list),"Invalid volumes")
        mapped=[]
        for v in mounts:
            ensure(isinstance(v,str),"Use short-form volume mounts")
            parts=v.split(":")
            ensure(2<=len(parts)<=3,"Mount must be source:target[:ro]")
            source,target=parts[:2]
            ensure(target.startswith("/") and not target.startswith(("/proc","/sys","/dev","/run/docker")),"Unsafe mount target")
            if source.startswith("."):
                source=str(local_path(root,source))
                ensure(len(parts)==3 and parts[2]=="ro","Project bind mounts must be read-only")
            else:
                ensure(re.fullmatch(r"[A-Za-z0-9_-]+",source) and source in c.get("volumes",{}),"Use declared, project-scoped named volumes")
            mapped.append(":".join([source,target]+parts[2:]))
        if mounts: s["volumes"]=mapped
        if "env_file" in s:
            files=s["env_file"] if isinstance(s["env_file"],list) else [s["env_file"]]
            s["env_file"]=[str(local_path(root,x)) for x in files]
        # Avoid passing controller environment through to app services.
        if isinstance(s.get("environment"),list):
            ensure(all(isinstance(x,str) and "=" in x for x in s["environment"]),"Environment entries require explicit values")
        if isinstance(s.get("environment"),dict):
            ensure(all(x is not None for x in s["environment"].values()),"Environment entries require explicit values")
        s.setdefault("restart","unless-stopped")
    for section in ("volumes","networks"):
        for key,val in c.get(section,{}).items():
            ensure(val is None or val=={},f"{section} must be local defaults, without external drivers or names")
    selected=m["service"]
    if selected is None:
        candidates=[]
        for n,s in services.items():
            for value in s.get("ports",[]):
                if isinstance(value,int) and value==m["container_port"] or isinstance(value,str) and value.split(":")[-1].split("/")[0]==str(m["container_port"]):
                    candidates.append(n); break
        if len(candidates)==1: selected=candidates[0]
        elif len(services)==1: selected=next(iter(services))
        else: raise DeployError("Specify service in manifest (multiple services)")
    ensure(selected in services,"Selected service missing")
    for s in services.values(): s.pop("ports",None)
    services[selected]["ports"]=[f"127.0.0.1:{port}:{m['container_port']}"]
    c.pop("name",None); c.pop("version",None)
    out=root/".whodrey-compose.json"
    ensure(not out.exists(),"Reserved Compose filename exists in repository")
    write_json(out,c)
    return out
def docker(project,file,*args):
    return command(["docker","compose","--project-name",project,"--project-directory",str(file.parent),"-f",str(file),*args],cwd=file.parent)
def healthy(port,path):
    for _ in range(30):
        try:
            with OPENER.open(f"http://127.0.0.1:{port}{path}",timeout=3) as r:
                if 200<=r.status<400: return True
        except urllib.error.HTTPError as e:
            if 300<=e.code<400: return True
        except (OSError,urllib.error.URLError): pass
        time.sleep(2)
    return False
def clone(config,repo,branch,sha,root):
    ensure(not root.exists(),"Revision directory exists already")
    root.parent.mkdir(parents=True,exist_ok=True)
    extra={"GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_TERMINAL_PROMPT":"0",
           "GIT_ASKPASS":"/opt/whodrey-deploy/git-askpass","DEPLOY_GITHUB_TOKEN":config["github_token"]}
    url="https://github.com/"+config["organization"]+"/"+repo+".git"
    command(["git","-c","credential.helper=","-c","core.hooksPath=/dev/null","clone","--depth","1","--single-branch","--branch",branch,"--",url,str(root)],extra=extra)
    ensure(command(["git","rev-parse","HEAD"],cwd=root,capture=True)==sha,"Branch changed while cloning; retry next poll")
    for p in root.rglob("*"):
        if p.is_symlink(): ensure(p.resolve().is_relative_to(root.resolve()),"Repository symlink escapes checkout")
def zone_info(config):
    zones=cf(config,"/zones?name="+urllib.parse.quote(config["zone"])+"&status=active")
    ensure(len(zones)==1,"Configured Cloudflare zone not found uniquely")
    return zones[0]["id"],zones[0]["account"]["id"]
def tunnel_setup(config):
    zone,account=zone_info(config)
    state=ROOT/"tunnel.json"
    current=load_json(state,None)
    if current:
        ensure(current["account"]==account and current["zone"]==zone,"Tunnel account mismatch")
        return current
    tunnels=cf(config,f"/accounts/{account}/cfd_tunnel?name=whodrey-hosting&is_deleted=false")
    ensure(not tunnels,"A hosting tunnel already exists; inspect before taking ownership")
    t=cf(config,f"/accounts/{account}/cfd_tunnel","POST",{"name":"whodrey-hosting","config_src":"cloudflare"})
    current={"zone":zone,"account":account,"id":t["id"]}
    write_json(state,current)
    return current
def confirm_access(config,t,host):
    # Protected routes are exposed only after an explicit Cloudflare Access application and policy.
    emails=config.get("access_emails",[])
    ensure(emails,"Protected deployment needs explicit Access allow-list")
    base=f"/accounts/{t['account']}/access/apps"
    apps=cf(config,base+"?per_page=100")
    matches=[a for a in apps if a.get("domain")==host]
    ensure(len(matches)<=1,"Multiple Access apps match hostname")
    if not matches:
        app=cf(config,base,"POST",{"name":"Hosting: "+host,"domain":host,"type":"self_hosted","session_duration":"24h"})
        cf(config,base+"/"+app["id"]+"/policies","POST",{"name":"Allowed accounts","decision":"allow","include":[{"email":{"email":e}} for e in emails],"precedence":1})
        matches=[app]
    policies=cf(config,base+"/"+matches[0]["id"]+"/policies")
    ensure(policies and all(p.get("decision") in ("allow","deny") for p in policies),"Unexpected/empty Access policies; inspect manually")
    allowed=[p for p in policies if p.get("decision")=="allow"]
    ensure(len(allowed)==1,"Unexpected Access allow policies")
    includes=allowed[0].get("include",[])
    ensure(includes and all(set(i)=={"email"} for i in includes) and {i["email"]["email"] for i in includes}==set(emails),"Access policy differs from configured allow-list")
def publish(config,m,port):
    t=tunnel_setup(config)
    host=m["hostname"]; target=t["id"]+".cfargotunnel.com"
    base=f"/accounts/{t['account']}/cfd_tunnel/{t['id']}/configurations"
    recbase=f"/zones/{t['zone']}/dns_records"
    records=cf(config,recbase+"?name="+urllib.parse.quote(host))
    ensure(len(records)<=1 and all(r.get("type")=="CNAME" and r.get("content")==target and r.get("proxied") for r in records),"DNS hostname collision")
    if m["access"]=="protected": confirm_access(config,t,host)
    configdata=cf(config,base) or {}
    ingress=(configdata.get("config") or {}).get("ingress") or []
    service=f"http://127.0.0.1:{port}"
    matches=[r for r in ingress if r.get("hostname")==host]
    ensure(not matches or len(matches)==1 and matches[0].get("service")==service,"Tunnel hostname collision")
    if not matches:
        fallback=[r for r in ingress if not r.get("hostname")]
        ensure(not fallback or fallback==[{"service":"http_status:404"}],"Unexpected tunnel catch-all; inspect manually")
        new=[r for r in ingress if r.get("hostname")]+[{"hostname":host,"service":service},{"service":"http_status:404"}]
        cf(config,base,"PUT",{"config":{**(configdata.get("config") or {}),"ingress":new}})
    if not records: cf(config,recbase,"POST",{"type":"CNAME","name":host,"content":target,"proxied":True})
def process(config,repo,branch,sha,manifest,state):
    m=normalize_manifest(manifest,config["zone"])
    if not m: return
    key=repo.lower()
    prev=state.get(key)
    if prev and prev["sha"]==sha: return
    ensure(not prev or m["hostname"]==prev["hostname"] and m["access"]==prev["access"],"Changing an existing hostname/access mode requires manual migration")
    ensure(all(v["hostname"]!=m["hostname"] for k,v in state.items() if k!=key),"Hostname already allocated")
    used={v["port"] for k,v in state.items() if k!=key}
    port=prev["port"] if prev else m["host_port"] or next(p for p in range(18000,30000) if p not in used)
    ensure(port not in used and (m["host_port"] is None or port==m["host_port"]),"Host port collision/change")
    ensure(m["access"]=="private" or config.get("cloudflare_token"),"Public routing is not configured")
    if m["access"]=="protected": ensure(config.get("access_emails"),"Protected routing is not configured")
    project="wd-"+re.sub(r"[^a-z0-9-]","-",key)
    ensure(not any(v.get("project")==project for k,v in state.items() if k!=key),"Compose project collision")
    root=ROOT/"releases"/project/sha
    # Separate retries preserve previous failed work without deleting files.
    if root.exists(): root=Path(str(root)+"-"+str(time.time_ns()))
    clone(config,repo,branch,sha,root)
    file=prepare_compose(root,m,project,sha,port)
    print(f"Deploying {repo}@{sha[:8]} on localhost:{port}",flush=True)
    docker(project,file,"config","--quiet")
    docker(project,file,"build")
    try:
        docker(project,file,"up","-d","--remove-orphans","--wait","--wait-timeout","90")
        ensure(healthy(port,m["health_path"]),"HTTP health check failed")
        if m["access"]!="private": publish(config,m,port)
    except Exception:
        if prev: docker(project,Path(prev["compose"]),"up","-d","--remove-orphans","--wait","--wait-timeout","90")
        else: docker(project,file,"down")
        raise
    state[key]={"sha":sha,"hostname":m["hostname"],"port":port,"access":m["access"],"compose":str(file),"project":project}
    write_json(ROOT/"deployments.json",state)
    print(f"Deployed {repo}: {m['access']} {m['hostname']}",flush=True)
def poll(config):
    state=load_json(ROOT/"deployments.json",{})
    for page in range(1,101):
        repos=gh(config,f"/orgs/{config['organization']}/repos?type=all&per_page=100&page={page}")
        for r in repos:
            if r["archived"] or r.get("is_template") or r.get("fork") or r.get("default_branch")!="main": continue
            repo=r["name"]
            try:
                ensure(re.fullmatch(r"[A-Za-z0-9_.-]+",repo),"Invalid repo name")
                manifest=gh(config,f"/repos/{config['organization']}/{repo}/contents/{MANIFEST}?ref=main",absent=True)
                if not manifest or manifest.get("size",0)>16384: continue
                raw=yaml.safe_load(base64.b64decode(manifest["content"]))
                if not normalize_manifest(raw,config["zone"]): continue
                commit=gh(config,f"/repos/{config['organization']}/{repo}/commits/main")["sha"]
                ensure(re.fullmatch(r"[0-9a-f]{40}",commit),"Invalid commit sha")
                # Read manifest at exact revision; clone verifies HEAD is still the same commit.
                manifest=gh(config,f"/repos/{config['organization']}/{repo}/contents/{MANIFEST}?ref={commit}")
                process(config,repo,"main",commit,yaml.safe_load(base64.b64decode(manifest["content"])),state)
            except Exception as e: print(f"{repo}: {type(e).__name__}: {e}",flush=True)
        if len(repos)<100: return
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("command",choices=["poll","tunnel","status"])
    args=parser.parse_args()
    if args.command=="status":
        print(json.dumps(load_json(ROOT/"deployments.json",{}),indent=2)); return
    config=load_json(CONFIG,{})
    if args.command=="tunnel":
        t=tunnel_setup(config)
        token=cf(config,f"/accounts/{t['account']}/cfd_tunnel/{t['id']}/token")
        path=CONFIG.parent/"tunnel.token"
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(fd,"w") as f: f.write(token)
        # New tunnel gets a deny-by-default ingress. Do not overwrite existing route configuration.
        base=f"/accounts/{t['account']}/cfd_tunnel/{t['id']}/configurations"
        current=cf(config,base) or {}
        if not (current.get("config") or {}).get("ingress"):
            cf(config,base,"PUT",{"config":{"ingress":[{"service":"http_status:404"}]}})
        print("Hosting tunnel configured (token kept on VM).")
    else:
        ensure(config.get("github_token"),"GitHub credential not configured")
        poll(config)
if __name__=="__main__":
    try: main()
    except DeployError as e: sys.exit(str(e))
