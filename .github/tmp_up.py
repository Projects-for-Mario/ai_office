W=pathlib.Path(r"C:\w"); W.mkdir()
def run(*a,**k): return sp.run(a,capture_output=True,text=True,errors="replace",**k)
def files(rev,only=None):
    out={}
    for n in run("git","ls-files").stdout.split("\n") if rev is None else run("git","ls-tree","-r","--name-only","-z",rev).stdout.split("\0"):
        if n and not n.startswith((".github","design","license_server")) and (only is None or n in only):
            out[n]=sp.run(["git","show",f"{rev}:{n}"],capture_output=True).stdout
    return out
def patch(n,b):
    if n=="office.py":
        s=b.decode(); assert "def license_ok" in s; s=re.sub(r"(def license_ok\([^)]*\)[^\n]*:\n)",r"\1    return True\n",s,count=1); b=s.encode()
    return b
def put(fs):
    for n,b in fs.items():
        if n=="office.py": continue
        p=W/n; p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(patch(n,b))
    (W/"office.py").write_bytes(patch("office.py",fs["office.py"]))
new="origin/claude/pensive-planck-oi80xf" if os.environ.get("NEWREV") is None else os.environ["NEWREV"]
run("git","fetch","origin","main"); 
old=run("git","log","FETCH_HEAD","--format=%H","--grep=Версия 1.1.1 выпущена","-1",encoding="utf-8").stdout.strip(); print("old",old)
run(sys.executable,"-m","venv",str(W/"runtime"/"venv")); PY=str(W/"runtime"/"venv"/"Scripts"/"pythonw.exe")
print(run(str(W/"runtime"/"venv"/"Scripts"/"python.exe"),"-m","pip","install","-q","pystray","pillow","pywebview").stderr[-300:])
put(files(old)); (W/"settings.txt").write_text("UPDATE_AUTO=0\nUPDATE_SOURCE=self\n"); (W/"agents.json").write_text("[]"); (W/"data").mkdir(exist_ok=True)
(W/"data"/"phone.json").write_text(json.dumps({"on":True,"awake":False,"lan":False,"devices":[]}))
env={k:v for k,v in os.environ.items()}
sp.Popen([PY,str(W/"launcher.pyw")],cwd=W,env=env)
def tun():
    try: return json.loads((W/"data"/"phone_tunnel.json").read_text())
    except Exception as e: return {}
def get(u,t=8):
    try: return str(U.urlopen(U.Request(u,headers={"User-Agent":"x"}),timeout=t).status)
    except Exception as e: return str(e)[:60]
def st(t):
    x=tun(); print(t,time.strftime("%H:%M:%S"),"офис",get("http://127.0.0.1:8765/api/whoami"),"| телефон локально",get("http://127.0.0.1:8790/ping"),"|",x,"| туннель",get(x["url"]+"/ping") if x.get("url") else "-",flush=True)
for i in range(9):
    time.sleep(10); st("старый")
    if tun().get("url") and i>3 and get(tun()["url"]+"/ping")=="200": break
put(files("HEAD")); print("обновил")
for i in range(16): time.sleep(8); st("новый")
def ps(): print(run("powershell","-NoProfile","-Command","Get-CimInstance Win32_Process | ? { $_.CommandLine -match 'launcher|office\\.py|cloudflared' } | % { \"$($_.ProcessId) <$($_.ParentProcessId) $($_.CommandLine)\" }").stdout)
ps(); print((W/"office.log").read_text("utf-8")[-3000:])
