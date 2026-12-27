"""Reproduce first-window and peer startup on the exact published CI candidate. No endpoint values are logged."""
import os,subprocess,shutil,hashlib,time,re,json,tempfile,sys
from pathlib import Path
import desktop_unix_close as check
out=Path(os.environ["MKLINK_BUILD_OUTPUT_DIR"])/'x86_64-apple-darwin'
work=Path(os.environ['MKLINK_BUILD_WORK_DIR'])
home=work/'mac-home'
home.mkdir()
(home/'AppData').write_text('not a directory')
env={k:v for k,v in os.environ.items() if k not in {"PYTHONPATH","PYTHONHOME","MKLINK_BUILTIN_FLM_ROOT","MKLINK_STCP_LIBRARY","LOCALAPPDATA","MKLINK_PYOCD_HOME"} and not any(n in k for n in ('TOKEN','SECRET','PASSWORD'))}
env.update(PATH='/usr/bin:/bin:/usr/sbin:/sbin',HOME=str(home),MKLINK_STARTUP_TIMING='1')
mount=work/'mounted'
mount.mkdir()
manifest=json.loads((out/'build-manifest.json').read_bytes())
assert manifest['source_commit']=='d08e1f86f84af75a32784923df1eef47fd591fbd'
dmg,=out.glob('*.dmg')
assert hashlib.file_digest(dmg.open('rb'),'sha256').hexdigest()==next(i['sha256'] for i in manifest['files'] if i['name']==dmg.name)
subprocess.run(['hdiutil','attach','-nobrowse','-mountpoint',str(mount),str(dmg)],check=True)
try:
    app,=mount.glob('*.app')
    dest=work/app.name
    shutil.copytree(app,dest,symlinks=True)
finally:subprocess.run(['hdiutil','detach',str(mount)],check=True)
subprocess.run(['codesign','--verify','--deep','--strict',str(dest)],check=True)
binary=dest/'Contents/MacOS/mklink-ai-probe'
def sanitize(line):
    if re.search('token|password|secret|credential|authorization|bearer|cookie|api.key|ssh|https?://',line,re.I):return ''
    return re.sub('[0-9a-fA-F]{20,}','[id]',line[:280])
def report(root):
    for p in root.rglob('*'):
        if not p.is_file():continue
        if p.suffix=='.log':
            print('log',sanitize(p.name),p.stat().st_size)
            lines=p.read_bytes()[-5000:].decode('utf8',errors='replace').splitlines()
            for line in lines[-16:]:
                if re.search(r'failed|error|dyld|warning|exit|library|fatal|timed out|PYI-|File "|traceback|not found|ready|cannot|invalid',line,re.I):print(sanitize(line))
        if p.name.startswith('mklink-ai-probe-runtime-') and p.suffix=='.json':
            try:
                data=json.loads(p.read_bytes())
                print('runtime',sanitize(p.name),'keys',list(data.keys())[:15],'health',check.health(data) if 'port' in data else '-')
                if 'reason' in data:print(sanitize(data['reason']))
            except Exception as e:print(type(e).__name__)
def probe(proc,tmp):
    start=time.monotonic()
    for sec in (3,10,30,55,105):
        time.sleep(max(0,start+sec-time.monotonic()))
        print('elapsed',sec,'desktop exit',proc.poll(),'temp path length',len(str(tmp)))
        report(tmp.parent)
        result=subprocess.run(['ps','-axo','pid,ppid,stat,comm'],text=True,capture_output=True)
        for line in result.stdout.splitlines():
            if 'mklink' in line.lower() and ('sidecar' in line.lower() or 'ai-probe' in line.lower()):print(sanitize(line))
        if proc.poll() is not None:raise RuntimeError('early shutdown')
        for p in tmp.glob(f'mklink-ai-probe-runtime-{proc.pid}-*.json'):
            if not re.fullmatch(r'mklink-ai-probe-runtime-\d+-[a-f0-9]{32}\.json',p.name):continue
            if check.health(json.loads(p.read_bytes())):return original(proc,tmp)
    raise RuntimeError('no healthy proxy within diagnostic interval')
original=check.endpoint
check.endpoint=probe
for r in (work/'close-test',Path(tempfile.mkdtemp(dir='/tmp'))/'close-test'):
    try:print('launch',len(str(r)),check.run(binary,r,env))
    except Exception as e:print('failed',sanitize(str(e)));report(r)
try:
    result=subprocess.run([str(binary.with_name('mklink-sidecar')),'--version'],cwd=work,env=env,capture_output=True,text=True,timeout=60)
    print('standalone version exit',result.returncode)
    for line in result.stderr.splitlines()[-12:]:print(sanitize(line))
except Exception as e:print('standalone',type(e).__name__)
