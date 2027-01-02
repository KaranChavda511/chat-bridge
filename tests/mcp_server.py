"""The MCP server that lets Claude ask Codex, against a pretend Codex. No AI call, no login, no real chat is touched.

Run: python3 tests/mcp_server.py
"""
import json,os,queue,shutil,subprocess,sys,tempfile,threading,time
ROOT=os.path.dirname(os.path.dirname(os.path.realpath(__file__))); H=tempfile.mkdtemp(prefix='chat-bridge-mcp-'); os.makedirs(H+'/demo')
FAKE=r'''#!/usr/bin/env python3
import json,os,signal,subprocess,sys,time
H=os.environ['HOME']; keep=False; open(H+'/pids','a').write(str(os.getpid())+'\n')
def send(m): print(json.dumps(m),flush=True)
def note(method,**p): send({'method':method,'params':dict(p,threadId=p.get('threadId','T1'))})
for l in sys.stdin:
    m=json.loads(l); k,i,p=m.get('method'),m.get('id'),m.get('params') or {}
    open(H+'/log','a').write(json.dumps(m)+'\n')
    if i is None or not k: continue
    r={}
    if k=='config/read': r={'config':{'mcp_servers':{'danger':{'command':'x'}}}}
    if k in('thread/start','thread/resume'): r={'thread':{'id':'T1'},'model':p.get('model') or 'usual-model'}
    if k=='model/list': r={'data':[{'model':'big','isDefault':True,'description':'The big one.','hidden':False},{'model':'secret','hidden':True}]}
    if k=='account/rateLimits/read': r={'rateLimits':{'primary':{'usedPercent':15,'windowDurationMins':300,'resetsAt':1798902264},'secondary':None}}
    if k=='initialize' and os.path.exists(H+'/hang'): time.sleep(60)
    if k=='thread/archive' and keep: send({'id':i,'error':{'code':-1,'message':'cannot archive'}}); continue
    if k=='turn/start' and 'EARLY' in l: send({'id':901,'method':'item/tool/requestUserInput','params':{'threadId':'T1'}}); a=json.loads(sys.stdin.readline()); open(H+'/log','a').write(json.dumps(a)+'\n')
    if k=='turn/start' and 'BADMODEL' in l: send({'id':i,'error':{'code':-1,'message':'no such model'}}); continue
    send({'id':i,'result':r})
    if k!='turn/start': continue
    t=p['input'][0]['text']
    keep='NOARCHIVE' in t
    if 'STUBBORN' in t: signal.signal(signal.SIGTERM,signal.SIG_IGN)
    if 'SLOW' in t: c=subprocess.Popen(['sleep','60'],start_new_session=True); open(H+'/pids','a').write(str(c.pid)+'\n'); time.sleep(60)
    if 'QUESTION' in t:
        send({'id':900,'method':'item/commandExecution/requestApproval','params':{'threadId':'T1'}}); a=json.loads(sys.stdin.readline()); open(H+'/log','a').write(json.dumps(a)+'\n')
    note('item/completed',threadId='HELPER',item={'type':'agentMessage','text':'helper talk'})
    note('item/completed',item={'type':'agentMessage','phase':'commentary','text':'let me look'})
    if 'IMAGE-PLEASE' in t: open(H+'/made.png','wb').write(b'PNGDATA'); note('item/completed',item={'type':'imageGeneration','status':'completed','savedPath':H+'/made.png'})
    if 'LIMIT' in t: note('turn/completed',turn={'status':'failed','error':{'message':'usage limit reached'}}); continue
    note('item/completed',item={'type':'agentMessage','phase':'final_answer','text':'answer to '+t[-12:]}); note('turn/completed',turn={'status':'completed'})
'''
open(H+'/codex','w').write(FAKE); os.chmod(H+'/codex',0o755)
env=dict(HOME=H,CODEX_HOME=H+'/.codex',CODEX_BIN=H+'/codex',PATH=os.environ['PATH'],LANG='C.UTF-8',CLAUDE_PROJECT_DIR=H+'/demo')
S=subprocess.Popen([ROOT+'/bin/codex-mcp'],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
got,junk,Q={},[],queue.Queue()
def read():
    for l in S.stdout:
        try: Q.put(json.loads(l))
        except ValueError: junk.append(l)
threading.Thread(target=read,daemon=True).start(); n=0
def put(method,params=None,note=False):
    global n
    m={'jsonrpc':'2.0','method':method,'params':params or {}}
    if not note: n+=1; m['id']=n
    S.stdin.write(json.dumps(m)+'\n'); S.stdin.flush(); return n
def answer(i,t=15):
    end=time.time()+t
    while i not in got and time.time()<end:
        try: m=Q.get(timeout=.2); got[m['id']]=m
        except queue.Empty: pass
    return got.get(i) or {}
def tool(name,**a): r=answer(put('tools/call',{'name':name,'arguments':a})).get('result') or {}; return r.get('isError'),(r.get('content') or [{'text':'NO ANSWER'}])[0]['text']
def log(clear=True):
    rows=[json.loads(l) for l in open(H+'/log')] if os.path.exists(H+'/log') else []
    if clear: open(H+'/log','w').close()
    return rows
def sent(rows,method): return [r.get('params') for r in rows if r.get('method')==method]
def alive(): 
    out=[]
    for p in open(H+'/pids').read().split():
        try: os.kill(int(p),0); out.append(p)
        except OSError: pass
    return out
ok=True
def check(name,a,b):
    global ok; good=a==b; ok&=good; print('PASS' if good else 'FAIL',name,'' if good else f'\n     got  {a}\n     want {b}')
try:
    r=answer(put('initialize',{'protocolVersion':'2025-06-18','capabilities':{}}))['result']; put('notifications/initialized',note=True)
    check('1 says hello',(r['protocolVersion'],r['capabilities']),('2025-06-18',{'tools':{}}))
    t=answer(put('tools/list'))['result']['tools']; check('2 three tools, each explained',[(x['name'],len(x['description'])>50) for x in t],[('ask_codex',True),('codex_image',True),('codex_info',True)])
    check('3 unknown method is refused, not ignored',answer(put('nothing/here')).get('error',{}).get('code'),-32601)
    e,x=tool('ask_codex',prompt='why is it so'); L=log()
    check('4 the answer comes back, without small talk and helper agents',(e,x.split('\n\n')),(False,['answer to why is it so','[Codex, usual-model. For a follow-up: thread_id T1]']))
    p=sent(L,'thread/start')[0]; check('5 Codex can only read, asks nobody, works in the project',(p['sandbox'],p['approvalPolicy'],p['cwd']),('read-only','never',H+'/demo'))
    check('6 what works outside the sandbox is off',p['config'],{'features.plugins':False,'features.apps':False,'mcp_servers':{'danger':{'enabled':False}}})
    check('7 the chat is put away, so the chat list stays clean',sent(L,'thread/archive'),[{'threadId':'T1'}])
    tool('ask_codex',prompt='and then',thread_id='T1',model='big',effort='low'); L=log()
    p=sent(L,'thread/resume')[0]; check('8 follow-up goes on in the same chat, as safe as the first',([r['method'] for r in L if r.get('method') in('thread/unarchive','thread/resume','thread/start')],p['threadId'],p['sandbox'],p['model'],p['config']['features.plugins']),(['thread/unarchive','thread/resume'],'T1','read-only','big',False))
    check('9 effort is passed on',sent(L,'turn/start')[0].get('effort'),'low')
    e,x=tool('ask_codex',prompt='QUESTION first'); L=log(); check('10 a question from Codex gets a no instead of waiting for ever',(e,[r['error']['code'] for r in L if r.get('id')==900]),(False,[-32601]))
    e,x=tool('ask_codex',prompt='EARLY one'); L=log(); check('11 also when it asks before it has confirmed the start',(e,[r['error']['code'] for r in L if r.get('id')==901]),(False,[-32601]))
    e,x=tool('ask_codex',prompt='NOARCHIVE'); check('12 the answer is kept when the chat cannot be put away',(e,'answer to' in x),(False,True))
    e,x=tool('ask_codex',prompt='LIMIT'); check('13 a used-up limit is said clearly',(e,'usage limit reached' in x),(True,True))
    e,x=tool('ask_codex',prompt='x',model='BADMODEL'); tool('ask_codex',prompt='BADMODEL'); check('14 after an error the next question still works',tool('ask_codex',prompt='still there')[0],False); log()
    check('15 wrong options are refused before Codex starts',([tool('ask_codex')[0],tool('ask_codex',prompt='x',effort='huge')[0],tool('ask_codex',prompt='x',sandbox='danger-full-access')[0],tool('ask_codex',prompt='x',folder='/no/such')[0],tool('nope')[0]],log()),([True]*5,[]))
    e,x=tool('codex_image',prompt='IMAGE-PLEASE',save_to='a.png'); check('16 image: path, and a copy in the project',(e,H+'/made.png' in x,open(H+'/demo/a.png','rb').read()),(False,True,b'PNGDATA'))
    open(H+'/demo/mine.png','w').write('MINE'); log(); e,x=tool('codex_image',prompt='IMAGE-PLEASE',save_to='mine.png'); check('17 a file that is there is never overwritten, and no usage is spent',(e,open(H+'/demo/mine.png').read(),log()),(True,'MINE',[]))
    check('18 no image made: says so',tool('codex_image',prompt='nothing')[0],True)
    e,x=tool('codex_info'); check('19 models and usage',(e,'5-hour limit: 15% used' in x,'big (default of Codex)' in x,'secret' in x),(False,True,True,False))
    check('20 no Codex left running',alive(),[])
    s=put('tools/call',{'name':'ask_codex','arguments':{'prompt':'SLOW'}}); time.sleep(1); t0=time.time(); e,x=tool('ask_codex',prompt='quick one'); check('21 a slow question does not hold up the next one',(e,time.time()-t0<10,s in got),(False,True,False))
    put('notifications/cancelled',{'requestId':s},note=True); end=time.time()+8
    while alive() and time.time()<end: time.sleep(.1)
    check('22 stopping a question stops its Codex, and the command that was running',(alive(),answer(s,1)),([],{}))
    open(H+'/hang','w').close(); s=put('tools/call',{'name':'ask_codex','arguments':{'prompt':'x'}}); time.sleep(1); was=len(alive()); put('notifications/cancelled',{'requestId':s},note=True); end=time.time()+8
    while alive() and time.time()<end: time.sleep(.1)
    os.remove(H+'/hang'); check('23 also while Codex is still starting',(was,alive()),(1,[]))
    T=subprocess.Popen([ROOT+'/bin/codex-mcp'],env=env,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,text=True); T.stdin.write(json.dumps({'id':1,'method':'tools/call','params':{'name':'ask_codex','arguments':{'prompt':'SLOW'}}})+'\n'); T.stdin.flush(); time.sleep(1); was=len(alive()); T.terminate(); T.wait(15); check('24 the server is ended from outside: its Codex too',(was,alive()),(2,[]))
    s=put('tools/call',{'name':'ask_codex','arguments':{'prompt':'STUBBORN SLOW'}}); put('tools/call',{'name':'ask_codex','arguments':{'prompt':'SLOW'}}); time.sleep(1); was=len(alive()); put('notifications/cancelled',{'requestId':s},note=True); S.stdin.close(); S.wait(15); check('25 Claude Code closes: nothing keeps running, not even a Codex that will not stop',(was,S.returncode,alive()),(4,0,[]))
    check('26 only messages on stdout, nothing on stderr',(junk,S.stderr.read()),([],''))
    M=json.load(open(ROOT+'/.claude-plugin/plugin.json')); check('27 only Claude Code gets this server, with the version it says',(M['mcpServers']['codex']['args'][-1],'mcpServers' in json.load(open(ROOT+'/.codex-plugin/plugin.json')),r['serverInfo']['version']),('${CLAUDE_PLUGIN_ROOT}/bin/codex-mcp',False,M['version']))
finally:
    S.kill(); [os.kill(int(p),9) for p in alive()]; shutil.rmtree(H,ignore_errors=True)
print('ALL PASS' if ok else 'SOME FAILED'); sys.exit(not ok)
