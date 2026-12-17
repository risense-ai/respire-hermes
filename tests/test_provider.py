#!/usr/bin/env python3
"""Registration and CLI write-policy tests, independent of a live Runtime."""
import importlib.util
import os
from pathlib import Path

spec = importlib.util.spec_from_file_location("respire_test", Path(__file__).resolve().parents[1] / "__init__.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def check(name, passed):
    assert passed, name


# ---- 1) 注册与实例语义 ----
class FakeCtx:
    def __init__(self):
        self.providers, self.skills, self.hooks = [], [], {}

    def register_hook(self, name, callback):
        self.hooks[name] = callback

    def register_memory_provider(self, p):
        self.providers.append(p)

    def register_skill(self, name, path, desc):
        self.skills.append((name, str(path), desc))


ctx1, ctx2 = FakeCtx(), FakeCtx()
mod.register(ctx1)
mod.register(ctx2)
check("pre_tool_call registered", callable(ctx1.hooks.get("pre_tool_call")))
check("terminal missing parent blocked", ctx1.hooks["pre_tool_call"](tool_name="terminal", args={"command": "rsrs remember fact --importance important"})["action"] == "block")
check("unrelated terminal unaffected", ctx1.hooks["pre_tool_call"](tool_name="terminal", args={"command": "echo hello"}) is None)
literal_note = "Example: " + chr(96) + "rsrs --json remember --title demo --parent 0123abcd -- body" + chr(96)
heredoc = "cat > /tmp/notes.md <<'EOF'\n" + literal_note + "\nrsrs remember example\nEOF\n"
for command in (heredoc, 'cat <<-"END"\n\t' + literal_note + '\n\tEND',
                "cat <<'FIRST' <<'SECOND'\n" + literal_note + "\nFIRST\n" + literal_note + "\nSECOND\n"):
    check("quoted cat heredoc is literal", ctx1.hooks["pre_tool_call"](
        tool_name="terminal", args={"command": command}) is None)
for command in (heredoc + "rsrs remember example --importance important",
                heredoc.replace("<<'EOF'", "<<EOF"),
                heredoc.removesuffix("EOF\n"),
                heredoc.replace("cat", "bash", 1)):
    check("executable or unrecognized input still checked", ctx1.hooks["pre_tool_call"](
        tool_name="terminal", args={"command": command})["action"] == "block")
for command in ["rsrs remember 'body --parent aaaabbbb' --importance important", "rsrs remember fact --parent ''",
                "rsrs remember fact --parent aaaabbbb --force", "rsrs update deadbeef --clear-parent",
                "rsrs remember fact --parent none", "echo ok; rsrs remember fact",
                "echo ok\nrsrs remember fact", "rsrs remember fact --parent $P",
                "rsrs remember fact --parent aaaabbbb | cat", "env X=y rsrs remember fact",
                "rsrs --model-task-id task remember fact --importance important", "echo ok |& rsrs remember fact", ">out rsrs remember fact",
                "echo $(rsrs remember fact)", "npx rsrs remember fact --importance important",
                "rsrs >out.log remember fact --importance important --force",
                "rsrs remember combined --importance trivial --merge-ids aaaabbbb",
                "rsrs remember fact; echo --help", "rsrs remember -- --help",
                "rsrs update aaaabbbb --importance important",
                'echo "$(rsrs >out remember fact --importance important)"',
                'echo >"$(rsrs remember fact --force)"',
                "echo " + chr(96) + "rsrs remember fact --force" + chr(96)]:
    check("guard rejects unsafe CLI write", bool(mod.guard_memory_tool("terminal", {"command": command}, lambda p: True)))
check("read query remember unaffected", mod.guard_memory_tool("terminal", {"command": "rsrs recall remember --titles --json"}, lambda p: False) is None)
check("global flags write blocked", bool(mod.guard_memory_tool("terminal", {"command": "rsrs --client-only --json remember fact --importance important"}, lambda p: True)))
for command in ["rsrs remember fact --parent aaaabbbb",
                "rsrs remember fact --importance trivial",
                "rsrs remember fact --parent aaaabbbb --project p --tags t --type context --summary s --emotion -1 --clear-review-at",
                "rsrs update aaaabbbb --importance important",
                "rsrs remember diary",
                'rsrs remember "CPU dropped 50%" --importance important --parent aaaabbbb',
                'rsrs remember ">" --importance important --parent aaaabbbb']:
    check("legacy writes always use provider review", bool(mod.guard_memory_tool(
        "terminal", {"command": command}, lambda p: True, lambda target: True)))
for command in ["rsrs remember --help", 'bash -c "rsrs recall remember --titles --json"',
                'echo "$(rsrs --client-only recall remember)"',
                "echo 'rsrs remember fact --force'", 'echo "rsrs remember fact --force"']:
    check("read help and literal CLI content permitted", mod.guard_memory_tool(
        "terminal", {"command": command}, lambda p: True) is None)
check("native empty parent blocked", bool(mod.guard_memory_tool("respire_remember", {"importance": "trivial", "parent": ""}, lambda p: True)))
check("bound Hermes provider permitted", mod.guard_memory_tool("respire_remember", {"importance": "important", "parent": "aaaabbbb"}, lambda p: True, provider_tool=True) is None)
check("native force blocked", bool(mod.guard_memory_tool("respire_remember", {"parent": "aaaabbbb", "force": True}, lambda p: True)))
for action in ("remember", "update", "attach", "extract", "forget", "restore"):
    for prefix in ("memory_", "rsrs_", "mcp__rsrs__memory_", "mcp__respire__memory_", "mcp__memory__"):
        check("all unbound memory mutations blocked", bool(mod.guard_memory_tool(
            prefix + action, {"importance": "important", "parent": "aaaabbbb", "id": "bbbbcccc"}, lambda p: True)))
    for tool in ("terminal", "bash", "shell"):
        for command in ("rsrs " + action + " fact", "rsrs --client-only --json " + action + " fact",
                        'bash -c "rsrs ' + action + ' fact"', "echo $(rsrs " + action + " fact)"):
            check("legacy mutation blocked by hook", ctx1.hooks["pre_tool_call"](
                tool_name=tool, args={"command": command})["action"] == "block")
for tool in ("terminal", "bash", "shell", "powershell", "exec_command"):
    for command in ("curl -X POST http://127.0.0.1:15169/v1/memories",
                    "curl -XPOST http://127.0.0.1:15169/v1/memories",
                    "curl -d{} http://127.0.0.1:15169/v1/memories",
                    'bash -c "curl -d{} http://127.0.0.1:15169/v1/memories"',
                    'echo "$(curl -d{} http://127.0.0.1:15169/v1/memories)"',
                    'sh -c "curl -Ffile=@payload.json http://127.0.0.1:15169/v1/memories"',
                    'echo "$(curl -sTpayload.json http://127.0.0.1:15169/v1/memories)"',
                    "Invoke-RestMethod -Uri http://127.0.0.1:15169/v1/memories -Method POST -Body '{}'",
                    "fetch('http://127.0.0.1:15169/v1/memories', {method: 'POST'})",
                    '''python -c "import requests; requests.post('http://127.0.0.1:15169/v1/memories', json={})"''',
                    '''node -e "fetch('http://127.0.0.1:15169/v1/memories', {method: 'POST'})"'''):
        check("direct Runtime mutation blocked by hook", ctx1.hooks["pre_tool_call"](
            tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command})["action"] == "block")
    for command in ("curl http://127.0.0.1:15169/v1/memories/aaaabbbb",
                    "Invoke-RestMethod -Uri http://127.0.0.1:15169/v1/memories/aaaabbbb -Method GET"):
        check("direct Runtime reads unaffected", ctx1.hooks["pre_tool_call"](
            tool_name=tool, args={"command": command}) is None)
for command in (
        "xargs rsrs remember fact", "xargs -0 -I{} rsrs update aaaabbbb --content {}",
        r"find . -exec rsrs remember {} \;", "find . -execdir rsrs forget aaaabbbb +",
        "nice rsrs remember fact", "nice -n 5 rsrs attach aaaabbbb --parent bbbbcccc",
        "env X=y rsrs extract fact", "env -i nice -n 5 rsrs restore aaaabbbb",
        "echo ok; xargs rsrs remember fact", "echo ok | nice rsrs remember fact",
        "echo ok; env X=y rsrs remember fact", "X=y /usr/bin/nice rsrs remember fact",
        "/usr/bin/xargs /usr/local/bin/rsrs remember fact"):
    check("wrapped legacy write blocked: " + command, bool(mod.guard_memory_tool(
        "terminal", {"command": command}, lambda parent: True)))
for tool in ("terminal", "bash", "shell", "powershell", "exec_command"):
    for command in (
            'curl -XDELETE http://127.0.0.1:15169/v1/mem"ories"/aaaabbbb',
            "curl -X DELETE http://127.0.0.1:15169/v1/'memories'/aaaabbbb",
            r"curl -XDELETE http://127.0.0.1:15169/v1/mem\ories/aaaabbbb",
            'curl -d{} http://127.0.0.1:15169/v1/"dia"ry',
            "curl -sd@payload.json http://127.0.0.1:15169/v1/memories",
            "echo ok;curl -sd@payload.json http://127.0.0.1:15169/v1/memories",
            "curl -sTpayload.json http://127.0.0.1:15169/v1/memories",
            'curl -sFfile=@payload.json http://127.0.0.1:15169/v1/mem"ories"',
            'curl -sXDELETE http://127.0.0.1:15169/v1/"memories"/aaaabbbb',
            'curl -s"d"@payload.json http://127.0.0.1:15169/v1/memories',
            'curl --da"ta"={} http://127.0.0.1:15169/v1/memories'):
        check("dequoted or combined Runtime write blocked: " + command, ctx1.hooks["pre_tool_call"](
            tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command})["action"] == "block")
for command in (
        'bash -c "curl -fsS http://127.0.0.1:15169/v1/memories/aaaabbbb"',
        'sh -c "curl -I http://127.0.0.1:15169/v1/memories/aaaabbbb"',
        'echo "$(curl -fsS http://127.0.0.1:15169/v1/memories/aaaabbbb)"',
        'echo "`curl -fsS http://127.0.0.1:15169/v1/memories/aaaabbbb`"',
        'echo \'$(curl -d{} http://127.0.0.1:15169/v1/memories)\'',
        'curl -fsS http://127.0.0.1:15169/v1/mem"ories"/aaaabbbb',
        "curl -I http://127.0.0.1:15169/v1/memories/aaaabbbb",
        "xargs rsrs recall remember", r"find . -exec rsrs show aaaabbbb \;",
        "nice rsrs remember --help", "echo ok; env X=y rsrs recall remember",
        'echo "xargs rsrs remember fact"', 'echo "curl -sd@payload.json /v1/memories"'):
    check("wrapped reads and literal notes allowed: " + command, mod.guard_memory_tool(
        "terminal", {"command": command}, lambda parent: True) is None)

for tool in ("terminal", "bash", "shell", "powershell", "exec_command"):
    for prefix in ("FOO=bar", "env", "command", "FOO=bar env command"):
        for output in ("echo", "printf '%s\\n'"):
            command = f"{prefix} {output} curl -d{{}} http://127.0.0.1:15169/v1/memories"
            check("wrapped literal Runtime note allowed: " + command, ctx1.hooks["pre_tool_call"](
                tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command}) is None)

for tool in ("terminal", "bash", "shell", "exec_command"):
    for payload in ("-d{}", "-Ffile=@payload.json", "-sTpayload.json"):
        command = 'echo "`curl ' + payload + ' http://127.0.0.1:15169/v1/memories`"'
        check("backtick Runtime write blocked: " + command, ctx1.hooks["pre_tool_call"](
            tool_name=tool, args={"command": command})["action"] == "block")

for tool in ("terminal", "bash", "shell", "powershell", "exec_command"):
    for prefix in ("FOO=bar", "FOO=bar EMPTY= NOTE='two words'", "env", "env -i FOO=bar",
                   "env -u FOO", "env --unset=FOO --", "command", "command -p", "command --",
                   "sudo", "sudo -u root", "sudo --user=root --", "nohup",
                   "timeout 5s", "timeout -s TERM -k 1s 5s", "timeout --signal=TERM -- 5s",
                   "nice", "nice -n 5", "nice --adjustment=5",
                   "FOO=bar env -i command sudo -u root nohup timeout 5s nice -n 5",
                   "/usr/bin/env"):
        for shell in ("bash", "sh", "dash", "zsh"):
            for payload in ("-d{}", "-Ffile=@payload.json", "-sTpayload.json"):
                command = f'{prefix} {shell} -c "curl {payload} http://127.0.0.1:15169/v1/memories"'
                result = ctx1.hooks["pre_tool_call"](
                    tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command})
                check("wrapped shell Runtime write blocked: " + command, result and result["action"] == "block")
            command = f'{prefix} {shell} -c "curl -fsS http://127.0.0.1:15169/v1/memories/aaaabbbb"'
            check("wrapped shell Runtime read allowed: " + command, ctx1.hooks["pre_tool_call"](
                tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command}) is None)
for command in ('env echo \'bash -c "curl -d{} http://127.0.0.1:15169/v1/memories"\'',
                'FOO=bar printf \'%s\\n\' \'sh -c "curl -d{} http://127.0.0.1:15169/v1/memories"\'',
                'command -v bash -c "curl -d{} http://127.0.0.1:15169/v1/memories"',
                'command -V sh -c "curl -d{} http://127.0.0.1:15169/v1/memories"'):
    check("wrapped literal shell note allowed: " + command, mod.guard_memory_tool(
        "terminal", {"command": command}, lambda parent: True) is None)

for tool in ("terminal", "bash", "shell", "powershell", "exec_command"):
    for separator in (";", "&&", "||", "|", "\n"):
        for payload in ("-d{}", "-Tpayload.json"):
            command = f'echo ok{separator}bash -c "curl {payload} http://127.0.0.1:15169/v1/memories"'
            result = ctx1.hooks["pre_tool_call"](
                tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command})
            check("later shell Runtime write blocked: " + command, result and result["action"] == "block")
        for body in ("curl -fsS http://127.0.0.1:15169/v1/memories/aaaabbbb", "rsrs recall remember"):
            command = f'echo ok{separator}env sudo -u root bash -c "{body}"'
            check("later shell read allowed: " + command, ctx1.hooks["pre_tool_call"](
                tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command}) is None)
    for body in ("curl -d{} http://127.0.0.1:15169/v1/memories", "rsrs remember fact"):
        for command in (f'''echo "$(bash -c '{body}')"''',
                        f'''echo "$(env sudo -u root bash -c '{body}')"''',
                        f'''echo ok; env -S 'bash -c "{body}"' ''',
                        f'''env --split-string='bash -c "{body}"' '''):
            result = ctx1.hooks["pre_tool_call"](
                tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command})
            check("quoted nested write blocked: " + command, result and result["action"] == "block")
    for prefix in ("env -S", "env --split-string", "sudo -h host", "sudo --host=host",
                   "sudo -p prompt", "sudo --prompt=prompt", "sudo -u user",
                   "env -S sudo -h host -p prompt -u user"):
        for body in ("curl -d{} http://127.0.0.1:15169/v1/memories", "rsrs remember fact"):
            command = f'{prefix} bash -c "{body}"'
            result = ctx1.hooks["pre_tool_call"](
                tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command})
            check("wrapper option write blocked: " + command, result and result["action"] == "block")
        command = f'{prefix} bash -c "curl -fsS http://127.0.0.1:15169/v1/memories/aaaabbbb"'
        check("wrapper option read allowed: " + command, ctx1.hooks["pre_tool_call"](
            tool_name=tool, args={"cmd" if tool == "exec_command" else "command": command}) is None)
for command in ('''echo 'ok; bash -c "curl -d{} http://127.0.0.1:15169/v1/memories"' ''',
                '''printf '%s' 'ok&&bash -c "curl -d{} http://127.0.0.1:15169/v1/memories"' ''',
                '''echo '$(bash -c "curl -d{} http://127.0.0.1:15169/v1/memories")' ''',
                '''echo "$(bash -c 'curl -fsS http://127.0.0.1:15169/v1/memories/aaaabbbb')"''',
                '''env -S 'bash -c "curl -fsS http://127.0.0.1:15169/v1/memories/aaaabbbb"' '''):
    check("quoted separators and nested reads allowed: " + command, mod.guard_memory_tool(
        "terminal", {"command": command}, lambda parent: True) is None)

for tool in ("terminal", "bash", "shell", "powershell", "exec_command"):
    for prefix, quote in (("env -S ", "'"), ("env -S ", '"'),
                          ("env --split-string=", "'"), ("env --split-string=", '"'),
                          ("echo ok; env -S ", "'")):
        for body in ("rsrs remember fact", "curl -d{} http://127.0.0.1:15169/v1/memories",
                     "FOO=1 curl -Ffile=@payload.json http://127.0.0.1:15169/v1/memories"):
            command = prefix + quote + body + quote
            result = ctx1.hooks["pre_tool_call"](tool_name=tool, args={"command": command})
            check("split-string direct write blocked: " + command, result and result["action"] == "block")
        command = prefix + quote + "curl -fsS http://127.0.0.1:15169/v1/memories/aaaabbbb" + quote
        check("split-string direct read allowed: " + command, ctx1.hooks["pre_tool_call"](
            tool_name=tool, args={"command": command}) is None)
    for prefix in ("busybox", "/bin/busybox", "env busybox", "echo ok; busybox"):
        for body in ("rsrs remember fact", "curl -d{} http://127.0.0.1:15169/v1/memories"):
            command = f'{prefix} sh -c "{body}"'
            result = ctx1.hooks["pre_tool_call"](tool_name=tool, args={"command": command})
            check("busybox shell write blocked: " + command, result and result["action"] == "block")
        command = f'{prefix} sh -c "rsrs recall remember"'
        check("busybox shell read allowed: " + command, ctx1.hooks["pre_tool_call"](
            tool_name=tool, args={"command": command}) is None)
    for command in (
            '''V=http://127.0.0.1:15169/v1/memories; curl -X POST -d '{}' "$V"''',
            '''V=http://127.0.0.1:15169/v1/memories; curl -X POST -d '{}' "${V}"''',
            '''curl -X POST -d '{}' --url="$V"''',
            '''curl -d '{}' --url "$V"''',
            '''curl -d '{}' https://example.com/upload "$V"''',
            '''curl -d '{}' https://example.com/upload --url "$V"''',
            '''curl -d '{}' https://example.com/upload --url="$V"''',
            '''curl -X POST -d '{}' "$V"''',
            '''wget --post-data='{}' "$V"''',
            "A=/v1/; B=memories; curl -d{} http://127.0.0.1:15169$A$B",
            'A=/v1/; B=diary; curl -XPOST "http://127.0.0.1:15169${A}${B}"',
            "A=/v1/; B=memories; wget --post-data={} http://127.0.0.1:15169$A$B",
            "A=/v1/; B=memories; wget --post-file=payload.json http://127.0.0.1:15169$A$B"):
        result = ctx1.hooks["pre_tool_call"](tool_name=tool, args={"command": command})
        check("dynamic write URL blocked: " + command, result and result["action"] == "block")
    for option in ("-o", "--output", "--cacert", "-H", "--header", "-A", "--user-agent",
                   "-e", "--referer", "--retry-delay", "-d", "-F", "-T", "-so"):
        for arguments in (f'{option} "$VALUE" https://example.com/upload',
                          f'https://example.com/upload {option} "$VALUE"'):
            command = 'curl -d @payload.json ' + arguments
            check("external upload with variable option allowed: " + command, ctx1.hooks["pre_tool_call"](
                tool_name=tool, args={"command": command}) is None)
    for command in (
            'curl -d @payload.json -o "$OUT" https://example.com/upload',
            'curl -d @payload.json --cacert "$CERT" --retry-delay "$DELAY" https://example.com/upload',
            'V=http://127.0.0.1:15169/v1/memories; curl -fsS "$V"',
            'curl -d @payload.json https://example.com/upload; grep -R "/v1/memories" .',
            'grep -R "/v1/memories" .; curl -d @payload.json https://example.com/upload',
            'curl -d @payload.json https://example.com/upload; echo "/v1/memories"',
            'echo "/v1/memories"; curl -d @payload.json https://example.com/upload',
            'V=http://127.0.0.1:15169/v1/memories; curl -d @payload.json https://example.com/upload',
            'curl -d "$BODY" https://example.com/upload',
            'curl -sd "$BODY" https://example.com/upload',
            'wget --post-data "$BODY" https://example.com/upload',
            "A=/v1/; B=memories; curl -fsS http://127.0.0.1:15169$A$B",
            "A=/v1/; B=memories; wget http://127.0.0.1:15169$A$B",
            "echo -d{}; curl http://127.0.0.1:15169$A$B",
            "curl -d{} https://example.com/fixed; echo http://127.0.0.1:15169$A$B"):
        check("dynamic reads and separate segments allowed: " + command, ctx1.hooks["pre_tool_call"](
            tool_name=tool, args={"command": command}) is None)
for tool in ("terminal", "bash", "shell", "powershell", "exec_command"):
    for command in (
            '''V=http://127.0.0.1:15169/v1/memories; eval "curl -XPOST -d '{}' $V"''',
            '''V=http://127.0.0.1:15169/v1/memories; C="curl -XPOST -d '{}' $V"; eval "$C"''',
            '''V=http://127.0.0.1:15169/v1/diary; eval 'wget --post-data={} "$V"' ''',
            '''eval 'rsrs remember fact' ''',
            '''echo http://127.0.0.1:15169/v1/memories | xargs -I{} sh -c 'curl -XPOST -d "{}" {}' ''',
            '''echo http://127.0.0.1:15169/v1/memories |& xargs -I{} sh -c 'curl -XPOST -d "{}" {}' ''',
            '''echo http://127.0.0.1:15169/v1/memories | stdbuf -o0 xargs curl -XPOST -d '{}' ''',
            '''V=http://127.0.0.1:15169/v1/memories; X=$'\\x2dXPOST'; D=$'\\x2dd{}'; C="curl $X $D $V"; eval "$C"''',
            '''V=http://127.0.0.1:15169/v1/memories; echo "$V" | xargs curl -XPOST -d '{"content":"x"}' ''',
            '''echo http://127.0.0.1:15169/v1/memories > /tmp/u; xargs curl -XPOST -d @payload < /tmp/u''',
            '''xargs -a /tmp/u curl -XPOST -d '{}' ''',
            '''xargs --arg-file=/tmp/u curl -XPOST -d '{}' ''',
            '''time -p curl -XPOST http://127.0.0.1:15169/v1/memories''',
            '''time -p curl -d{} http://127.0.0.1:15169/v1/memories''',
            '''V=http://127.0.0.1:15169/v1/memories; echo "$V" | xargs -I{} sh -c 'curl -d x {}' ''',
            '''V=http://127.0.0.1:15169/v1/memories; echo "https://example.com" "$V" | xargs curl -XPOST -d '{}' ''',
            '''U=http://127.0.0.1:15169/v1/memories; (curl -XPOST -d x "$U")''',
            '''echo http://127.0.0.1:15169/v1/memories | xargs --process-slot-var slot curl -XPOST -d '{}' '''):
        result = ctx1.hooks["pre_tool_call"](tool_name=tool, args={"command": command})
        check("eval/xargs write blocked: " + command, result and result["action"] == "block")
    for prefix in ("xargs", "/usr/bin/xargs", "env sudo -u root xargs"):
        for option in ("", "-I {}", "-I{}", "-n 1", "-n1", "-L 1", "-P 2", "-d ,",
                       "-E EOF", "-0 -r -t", "--replace={}", "--replace {}",
                       "--max-args 1", "--max-args=1", "--"):
            for target in ("http://127.0.0.1:15169/v1/memories", "/v1/diary", "15169"):
                for payload in ("curl -XPOST -d '{}'", "curl --data-binary=@payload.json",
                                "curl -sTpayload.json", "wget --post-data='{}'"):
                    command = f"echo '{target}' | {prefix} {option} {payload}"
                    result = ctx1.hooks["pre_tool_call"](tool_name=tool, args={"command": command})
                    check("xargs Runtime write blocked: " + command, result and result["action"] == "block")
            command = f"echo http://127.0.0.1:15169/v1/memories | {prefix} {option} curl -fsS"
            check("xargs Runtime read allowed: " + command, ctx1.hooks["pre_tool_call"](
                tool_name=tool, args={"command": command}) is None)
    for command in (
            'curl -d @payload.json https://example.com/upload; grep -R "/v1/memories" .',
            'curl -d @payload.json -o "$OUT" https://example.com/upload',
            "echo https://example.com/upload | xargs -n 1 curl -d @payload.json",
            "echo http://127.0.0.1:15169/v1/memories | xargs -I {} curl -fsS {}",
            "echo /v1/diary | xargs --max-args=1 wget",
            "echo http://127.0.0.1:15169/v1/memories | xargs echo curl -d{}",
            '''eval 'curl -fsS http://127.0.0.1:15169/v1/memories' ''',
            '''eval 'curl -d @payload.json -o "$OUT" https://example.com/upload' ''',
            '''echo 'eval "curl -d{} http://127.0.0.1:15169/v1/memories"' ''',
            "echo harmless | xargs curl -d{} https://example.com/upload # /v1/memories 15169",
            "echo https://example.com/upload | xargs curl -d @payload.json; echo /v1/memories",
            "echo https://example.com/upload | xargs curl -d @payload.json; echo 15169",
            "echo http://127.0.0.1:15169/v1/memories | xargs -I{} sh -c 'curl -fsS {}'",
            "echo https://example.com/upload | xargs curl -d @payload.json | grep /v1/memories",
            '''V=http://127.0.0.1:15169/v1/memories; C="curl -fsS $V"; eval "$C"; echo POST; echo /v1/memories''',
            '''V=http://127.0.0.1:15169/v1/memories; C="curl -fsS $V"; eval "$C"'''):
        check("eval reads and unrelated uploads allowed: " + command, ctx1.hooks["pre_tool_call"](
            tool_name=tool, args={"command": command}) is None)

for command in (
        r'echo "\$(curl -d{} http://127.0.0.1:15169/v1/memories)"',
        r'echo "\$(rsrs remember fact)"',
        "echo ok # $(curl -d{} http://127.0.0.1:15169/v1/memories)",
        "echo ok # $(rsrs remember fact)",
        "echo ok # 'unterminated $(curl -d{} http://127.0.0.1:15169/v1/memories)",
        'echo "# $(curl -fsS http://127.0.0.1:15169/v1/memories)"'):
    check("escaped substitutions and comments allowed: " + command, ctx1.hooks["pre_tool_call"](
        tool_name="terminal", args={"command": command}) is None)
for command in (
        'echo "# $(curl -d{} http://127.0.0.1:15169/v1/memories)"',
        r'echo \# $(rsrs remember fact)',
        'echo word#$(rsrs remember fact)',
        "echo ok # harmless\ncurl -d{} http://127.0.0.1:15169/v1/memories",
        r'echo "\\$(curl -d{} http://127.0.0.1:15169/v1/memories)"'):
    result = ctx1.hooks["pre_tool_call"](tool_name="terminal", args={"command": command})
    check("active substitutions and lines still blocked: " + command, result and result["action"] == "block")

for action in ("update", "attach"):
    for parent_key in ("parent", "parent_id"):
        for target, parent in (("aaaabbbb", "aaaabbbb"),
                               ("aaaabbbb", "aaaabbbb11112222"),
                               ("aaaabbbb11112222", "aaaabbbb")):
            check("explicit self-parent blocked even after ID resolution", bool(mod.guard_memory_tool(
                "respire_" + action, {"id": target, parent_key: parent, "importance": "important"},
                lambda value: True,
                lambda value: {"id": "aaaabbbb11112222", "parent_id": "bbbbcccc11112222"},
                provider_tool=True)))
        check("distinct parent allowed for reviewed mutation", mod.guard_memory_tool(
            "respire_" + action, {"id": "aaaabbbb", parent_key: "bbbbcccc", "importance": "important"},
            lambda value: True,
            lambda value: {"id": value + "11112222", "parent_id": "bbbbcccc11112222"},
            provider_tool=True) is None)
check("promotion with an existing self-parent blocked", bool(mod.guard_memory_tool(
    "respire_update", {"id": "aaaabbbb", "importance": "important"}, lambda value: True,
    lambda value: {"id": "aaaabbbb11112222", "parent_id": "aaaabbbb11112222"}, provider_tool=True)))
check("promotion with a valid existing parent allowed", mod.guard_memory_tool(
    "respire_update", {"id": "aaaabbbb", "importance": "important"}, lambda value: True,
    lambda value: {"id": "aaaabbbb11112222", "parent_id": "bbbbcccc11112222"}, provider_tool=True) is None)
check("register 注册 provider", len(ctx1.providers) == 1 and ctx1.providers[0].name == "respire")
check("register 每次 new 实例（禁单例）", ctx1.providers[0] is not ctx2.providers[0])
check("register 注册技能 respire", ctx1.skills and ctx1.skills[0][0] == "respire"
      and os.path.isfile(ctx1.skills[0][1]))
check("name 属性", mod.RespireMemoryProvider().name == "respire")

check("pre_llm_call registered", callable(ctx1.hooks.get("pre_llm_call")))
import sys as _sys
_sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import respire_runtime as _rt_mod
_del_calls = []
_del_client = _rt_mod.RuntimeClient(url="http://127.0.0.1:15169", token="t")
_del_h = {"status": "ready", "store_ready": True, "workspace_mode": "normal", "account_id": "a1", "instance_id": "i1", "generation": 1, "capabilities": []}
_del_client.health_info = _del_h
_del_client.health = lambda: _del_h
_del_client._send = lambda url, path, method="GET", body=None, timeout=1000, owner_token=None, proof=None: (_del_h if path == "/v1/health" else _del_calls.append((method, path, body)) or None)
_del_client.request("DELETE", "/v1/memories/00000000-0000-0000-0000-000000000001")
check("empty DELETE sends no body after scope check", _del_calls == [("DELETE", "/v1/memories/00000000-0000-0000-0000-000000000001", None)])
print("Provider registration and write guard checks passed.")
