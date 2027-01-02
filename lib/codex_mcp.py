"""Lets Claude ask Codex something in the middle of a chat. Claude Code starts this file itself, as an MCP server: one JSON
message per line comes in on stdin, the answers go out on stdout, and nothing else may be printed there.

Every tool call starts its own Codex app-server, so calls can run side by side and one can be stopped alone.
Unlike the moving of chats, this does use AI: the user's Codex usage.
"""
import json, os, shutil, signal, subprocess, sys, threading, time
import chat_bridge as cb

LIMIT = 25 * 60  # seconds for one answer
FOLLOW_UP = {'type': 'string', 'description': 'Continue an earlier Codex chat: the thread_id from that answer.'}
MODEL = {'type': 'string', 'description': "Codex model name. Leave it out for the user's default. codex_info lists the names."}
TOOLS = [
    {'name': 'ask_codex', 'title': 'Ask Codex',
     'description': 'Ask Codex (OpenAI) a question or for a second opinion, and get its answer. Use it when the user asks for Codex or a GPT '
                    'model, or when another model would really help, such as a bug you are stuck on or a risky design. Codex can read files in '
                    "the project but cannot change them. It does not see this chat, so give it all the context it needs. It uses the user's "
                    'Codex usage and sends the prompt, and the files Codex opens, to OpenAI: put no secrets in it. It can take some minutes.',
     'inputSchema': {'type': 'object', 'required': ['prompt'], 'properties': {
         'prompt': {'type': 'string', 'description': 'The full question, with file paths where they help.'},
         'model': MODEL,
         'effort': {'type': 'string', 'enum': ['low', 'medium', 'high', 'xhigh', 'max'],
                    'description': "How long Codex thinks. low for a quick question. Leave it out for the user's default."},
         'thread_id': FOLLOW_UP,
         'folder': {'type': 'string', 'description': 'Folder Codex works in. Default: this project.'}}},
     'annotations': {'readOnlyHint': True, 'openWorldHint': True}},
    {'name': 'codex_image', 'title': 'Make an image with Codex',
     'description': 'Make one image with the image generator built into Codex, and get the path of the file. Use it when the user wants a picture, '
                    "illustration, icon or texture. It uses the user's Codex usage and takes about a minute. Look at the file before you use it.",
     'inputSchema': {'type': 'object', 'required': ['prompt'], 'properties': {
         'prompt': {'type': 'string', 'description': 'What the image shows: subject, style, colours, background, shape, and any text in it.'},
         'save_to': {'type': 'string', 'description': 'Also copy the image to this new file (.png) or into this folder. Never overwrites a file.'},
         'thread_id': {'type': 'string', 'description': 'Change an image made earlier: the thread_id from that answer. Then the prompt says what to change.'}}},
     'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'openWorldHint': True}},
    {'name': 'codex_info', 'title': 'Codex models and usage',
     'description': 'List the Codex models this user can choose, and how much of the Codex usage limit is used. Needs no AI.',
     'inputSchema': {'type': 'object', 'properties': {}},
     'annotations': {'readOnlyHint': True, 'openWorldHint': True}},
]
IMAGE = """Make one image with your built-in image generation tool. Do not draw it with code and do not use another program or API.
If that tool is not available, say so and stop. When the image is there, reply with one short sentence.

The image:
"""


class Problem(Exception):
    """Something to tell Claude in plain words."""


def processes():
    """Everything that runs on this computer: {pid: (parent, start time)}."""
    try:
        out = subprocess.run(['ps', '-A', '-o', 'pid=', '-o', 'ppid=', '-o', 'lstart='], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    return {int(pid): (int(parent), start.strip()) for pid, parent, start in (l.split(None, 2) for l in out.splitlines())}


def below(top):
    """What a process started, and what that started: {pid: start time}."""
    rows, found, todo = processes(), {}, [top]
    while todo:
        parent = todo.pop()
        for pid, (its_parent, start) in rows.items():
            if its_parent == parent and pid not in found:
                found[pid] = start
                todo.append(pid)
    return found


class Codex(cb.Codex):
    def _next(self, deadline, what):
        """Nobody is there to answer a question from Codex, so it gets a no at once, also while it still owes us a reply."""
        while True:
            m = super()._next(deadline, what)
            if 'id' not in m or 'method' not in m:
                return m
            self._send({'id': m['id'], 'error': {'code': -32601, 'message': 'Nobody can answer this here. Go on without it.'}})


class Call:
    """One running tool call. stop() can come from another thread at any moment."""

    def __init__(self):
        self.codex, self.stopped, self.lock = None, False, threading.Lock()

    def start(self):
        try:
            return Codex(self.started)
        except BaseException:  # it runs already, but did not say hello
            self.end()
            raise

    def started(self, codex):
        with self.lock:
            self.codex = codex
            stopped = self.stopped
        if stopped:
            raise Problem('Stopped.')

    def end(self):
        with self.lock:
            codex, self.codex = self.codex, None
        if not codex:
            return
        started = below(codex.p.pid)
        codex.p.terminate()  # first the friendly way
        try:
            codex.p.wait(5)
        except subprocess.TimeoutExpired:
            started.update(below(codex.p.pid))
            codex.p.kill()
            codex.p.wait()
        # A command that Codex was running in its sandbox goes on without it, for example a dev server. The start time shows that
        # a number still belongs to the same process.
        now = processes()
        for pid, start in started.items():
            if pid in now and now[pid][1] == start:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass  # just gone

    def stop(self):
        self.stopped = True
        self.end()


def events(codex, end):
    """What Codex reports while it works."""
    while True:
        while codex.notes:
            m = codex.notes.pop(0)
            yield m['method'], m.get('params') or {}
        codex.notes.append(codex._next(end, 'the answer'))


def ask(call, prompt, model=None, effort=None, thread_id=None, folder=None):
    """One question to Codex. Returns (answer, paths of new images, thread id, model)."""
    where = os.path.abspath(os.path.expanduser(folder)) if folder else os.environ.get('CLAUDE_PROJECT_DIR') or os.getcwd()
    if not os.path.isdir(where):
        raise Problem(f'There is no folder {where}.')
    end, codex = time.time() + LIMIT, call.start()
    try:
        # The sandbox holds back only Codex's own commands. MCP servers, apps and plugins work outside it, so they are off.
        servers = (codex.call('config/read', {'cwd': where})['config'].get('mcp_servers') or {})
        setup = {'sandbox': 'read-only', 'approvalPolicy': 'never', 'config': {
            'features.plugins': False, 'features.apps': False, 'mcp_servers': {name: {'enabled': False} for name in servers}}}
        if model:
            setup['model'] = model
        if thread_id:
            if folder:
                setup['cwd'] = where
            codex.call('thread/unarchive', {'threadId': thread_id})
            got = codex.call('thread/resume', dict(setup, threadId=thread_id))
        else:
            got = codex.call('thread/start', dict(setup, cwd=where))
        tid = got['thread']['id']
        turn = {'threadId': tid, 'input': [{'type': 'text', 'text': prompt}]}
        if effort:
            turn['effort'] = effort
        codex.call('turn/start', turn)
        said, images, error = [], [], None
        for method, p in events(codex, end):
            if p.get('threadId') != tid:  # a helper agent of Codex
                continue
            item = p.get('item') or {}
            if method == 'item/completed' and item.get('type') == 'agentMessage' and item.get('phase') != 'commentary':
                said.append(item.get('text') or '')
            elif method == 'item/completed' and item.get('type') == 'imageGeneration' and item.get('savedPath'):
                images.append(item['savedPath'])
            elif method == 'turn/completed':
                if p['turn'].get('status') != 'completed':
                    error = (p['turn'].get('error') or {}).get('message') or 'Codex stopped before it was done.'
                break
        # Archived: a follow-up still works, and the chat list (and "the newest chat" of from-codex) stays the user's own.
        try:
            codex.call('thread/archive', {'threadId': tid}, 20)
        except (RuntimeError, OSError, SystemExit):
            pass  # the answer counts more than a clean list
        if error:
            raise Problem(f'Codex could not answer: {error}')
        return '\n\n'.join(t for t in said if t.strip()), images, tid, got.get('model') or model
    except RuntimeError as e:
        raise Problem(f'Codex refused: {e}')
    finally:
        call.end()


def target(save_to):
    """Where the copy goes, checked before any usage is spent. None: no copy."""
    if not save_to:
        return None
    path = os.path.join(os.environ.get('CLAUDE_PROJECT_DIR') or os.getcwd(), os.path.expanduser(save_to))
    if os.path.isdir(path):
        return path
    if os.path.lexists(path):
        raise Problem(f'{path} already exists and was not touched. Choose another name.')
    if not os.path.isdir(os.path.dirname(path)):
        raise Problem(f'There is no folder {os.path.dirname(path)}.')
    return path


def ask_codex(call, a):
    text, _, tid, model = ask(call, a['prompt'], a.get('model'), a.get('effort'), a.get('thread_id'), a.get('folder'))
    return f'{text or "Codex gave no answer."}\n\n[Codex, {model}. For a follow-up: thread_id {tid}]'


def codex_image(call, a):
    to = target(a.get('save_to'))
    text, images, tid, _ = ask(call, IMAGE + a['prompt'], effort='low', thread_id=a.get('thread_id'))
    if not images:
        raise Problem(f'Codex made no image. It said: {text or "nothing"}')
    out = [f'Image: {p}' for p in images]
    if to:
        path = os.path.join(to, os.path.basename(images[-1])) if os.path.isdir(to) else to
        try:
            with open(images[-1], 'rb') as src, open(path, 'xb') as dst:  # x: never over a file that is there
                shutil.copyfileobj(src, dst)
            out.append(f'Copy:  {path}')
        except OSError as e:
            out.append(f'The copy to {path} did not work: {e.strerror}.')
    return '\n'.join(out) + f'\n\n[To change it: thread_id {tid}]'


def codex_info(call, a):
    codex = call.start()
    try:
        models = codex.call('model/list', {})['data']
        limits = codex.call('account/rateLimits/read', None).get('rateLimits') or {}
    except RuntimeError as e:
        raise Problem(f'Codex refused: {e}')
    finally:
        call.end()
    out = []
    for w in (limits.get('primary'), limits.get('secondary')):
        if w:
            mins = w.get('windowDurationMins') or 0
            span = f'{mins // 1440}-day' if mins >= 1440 else f'{mins // 60}-hour'
            back = time.strftime('%d %b %H:%M', time.localtime(w['resetsAt'])) if w.get('resetsAt') else 'unknown'
            out.append(f'{span} limit: {w.get("usedPercent")}% used, starts again {back}')
    return '\n'.join(['Codex usage'] + (out or ['not known']) + ['', 'Models'] + [
        f'{m["model"]}{" (default of Codex)" if m.get("isDefault") else ""}: {m.get("description") or m.get("displayName")}'
        for m in models if not m.get('hidden')])


WORK = {'ask_codex': ask_codex, 'codex_image': codex_image, 'codex_info': codex_info}


def wrong(tool, a):
    """What is wrong with the arguments, or None."""
    known = tool['inputSchema']['properties']
    for k, v in a.items():
        if k not in known:
            return f'{tool["name"]} has no option "{k}".'
        if not isinstance(v, str):
            return f'"{k}" must be text.'
        if v and v not in known[k].get('enum', [v]):
            return f'"{k}" must be one of: {", ".join(known[k]["enum"])}.'
    for k in tool['inputSchema'].get('required', []):
        if not (a.get(k) or '').strip():
            return f'"{k}" is missing.'


def serve():
    cb.IN_APP = True
    out, lock, calls = sys.stdout, threading.Lock(), {}
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # stopped from outside: clean up too

    def send(m):
        with lock:
            out.write(json.dumps(dict(m, jsonrpc='2.0')) + '\n')
            out.flush()

    def work(rid, name, a):
        bad = True
        try:
            text, bad = WORK[name](calls[rid], a), False
        except Problem as e:
            text = str(e)
        except SystemExit as e:  # cb.die: Codex is missing, stopped, or took too long
            text = str(e.code)
        except Exception as e:
            text = f'It did not work: {type(e).__name__}: {e}'
        if not calls.pop(rid).stopped:  # nobody waits for the answer of a stopped call
            send({'id': rid, 'result': {'content': [{'type': 'text', 'text': text}], 'isError': bad}})

    try:
        for line in sys.stdin:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if not isinstance(m, dict) or 'method' not in m:
                continue
            method, rid, p = m['method'], m.get('id'), m.get('params') or {}
            if method == 'notifications/cancelled':
                call = calls.get(p.get('requestId'))
                if call:
                    threading.Thread(target=call.stop).start()
            elif rid is None:
                continue
            elif method == 'initialize':
                send({'id': rid, 'result': {'protocolVersion': p.get('protocolVersion') or '2025-06-18', 'capabilities': {'tools': {}},
                                            'serverInfo': {'name': 'chat-bridge-codex', 'title': 'Codex', 'version': '0.2.0'}}})
            elif method == 'ping':
                send({'id': rid, 'result': {}})
            elif method == 'tools/list':
                send({'id': rid, 'result': {'tools': TOOLS}})
            elif method == 'tools/call':
                tool, a = next((t for t in TOOLS if t['name'] == p.get('name')), None), p.get('arguments') or {}
                bad = wrong(tool, a) if tool else f'There is no tool "{p.get("name")}".'
                if bad:
                    send({'id': rid, 'result': {'content': [{'type': 'text', 'text': bad}], 'isError': True}})
                    continue
                calls[rid] = Call()
                threading.Thread(target=work, args=(rid, tool['name'], a)).start()
            else:
                send({'id': rid, 'error': {'code': -32601, 'message': f'{method} is not supported'}})
    except KeyboardInterrupt:
        pass
    finally:
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, signal.SIG_IGN)
        for call in list(calls.values()):  # Claude Code closed: leave no Codex running. Python waits for these threads.
            threading.Thread(target=call.stop).start()
