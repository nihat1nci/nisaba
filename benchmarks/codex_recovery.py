"""Offline Windows Codex regression. Only synthetic data and a disposable profile."""
from contextlib import ExitStack, closing
import json
from pathlib import Path
import subprocess
import sys
import tomllib
from tempfile import TemporaryDirectory

assert __debug__
here = Path(__file__).resolve()
sys.path.insert(0, str(here.parent))
sys.path.insert(0, str(here.parents[1] / "integrations/codex"))
from codex import Host, env_for
from context_cases import sample
from nisaba_client import (DiscoveryCosts, FunctionReader, NisabaClient, SymbolWorkspace,
                           WorkspaceSearch, codex_route, discovery_route, model_plan,
                           prepare_discovery, prepare_plan, prepare_turn)


def cut_once(exe, marker):
    # Forward discovery, then break the first request before it reaches the tool.
    with subprocess.Popen([exe, "mcp", "--stdio", "--context", "--repo", "--compact", "--direct"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        for line in sys.stdin.buffer:
            msg = json.loads(line)
            if msg["method"] == "tools/call" and not marker.exists():
                marker.touch()
                break
            child.stdin.write(line)
            child.stdin.flush()
            if "id" in msg:
                sys.stdout.buffer.write(child.stdout.readline())
                sys.stdout.buffer.flush()
        child.stdin.close()


def negative_checks():
    calls = []

    def rpc(method, **params):
        calls.append(params["tool"])
        return failure

    client = NisabaClient(lambda: (rpc, "test"))
    for tool, args in [
        ("memory", {"op": "add"}), ("repo", {"op": "clear"}), ("simulate", {}),
        ("review", {"files": {"a.py": "a" + "ğ" * 4096}}),
        ("review", {"files": {"a.rs": "fn test() {}"}}),
    ]:
        try:
            client.read(tool, args)
        except ValueError:
            continue
        raise AssertionError(tool)
    assert not calls
    for failure, attempts in [
        ({"error": {"code": -32603, "message": "Transport closed"}}, 2),
        ({"error": {"code": -32603, "message": "Other failure"}}, 1),
        ({"result": {"isError": True}}, 1),
    ]:
        calls.clear()
        try:
            client.read("doctor", {})
        except RuntimeError:
            assert calls == ["nisaba_doctor"] * attempts
        else:
            raise AssertionError("Persistent failure was hidden")


def check_server(opts, repository):
    assert opts[0] == "-c"
    server = tomllib.loads(opts[1])["mcp_servers"]["nisaba_v2"]
    if not repository:
        assert server["enabled"] is False
        return
    assert server.get("enabled", True) and server["required"]
    assert {"--compact", "--direct", "--repo"} <= set(server["args"])
    assert "--context" not in server["args"]
    assert set(server["enabled_tools"]) == {"nisaba_repo", "nisaba_doctor"}


def compact_mcp_plan(exe, root, task):
    fixture = here.parents[1] / "tests/fixtures/nee-mcp.json"
    frames = json.loads(fixture.read_bytes())["requests"][:2]
    frames.append(dict(jsonrpc="2.0", id=2, method="tools/call",
                       params=dict(name="nisaba_plan", arguments=task)))
    data = "".join(json.dumps(msg) + "\n" for msg in frames).encode()
    result = subprocess.run([exe, "mcp", "--stdio", "--compact"], cwd=root, input=data,
                            capture_output=True, timeout=10, check=True)
    init, reply = map(json.loads, result.stdout.splitlines())
    assert "result" in init and reply["id"] == 2 and not reply["result"]["isError"]
    return json.loads(reply["result"]["content"][0]["text"])


def check_routing(exe, root):
    files = {"main.py": "def work(): return 1", "notes.md": "context", "other.py": "def unused(): pass"}
    request = sample("inspect work", files, ["other.py"])
    request.pop("mode")
    request["task"]["limits"]["steps"] = 9

    def turn(req=request, *, repository=False, **kw):
        packet, opts = prepare_turn(exe, root, req, repository=repository, **kw)
        check_server(opts, repository)
        body = json.loads(packet)
        assert body["partial"] and body["messages"] == req["messages"]
        assert {item["path"] for item in body["evidence"]} == {"main.py", "notes.md"}
        return body

    for repository in (False, True):
        direct = turn(targets=["main.py"], repository=repository)
        assert "maestro_plan" not in direct
        promoted = turn(repository=repository)
        assert promoted["maestro_plan"]["intent"] == "review"
        assert {k: v for k, v in promoted.items() if k != "maestro_plan"} == direct

    for intent, gates in (("review", []), ("change", ["build_fix"]), ("publish", ["reviewer"])):
        task = dict(request["task"], intent=intent, paths=["main.py"])
        plan, opts = prepare_plan(exe, root, task, repository=True)
        check_server(opts, True)
        assert plan == compact_mcp_plan(exe, root, task)
        assert plan["job_id"] and plan["binding"] and plan["waves"]
        assert plan["intent"] == intent and plan["unsupported"] == plan["requires_approval"] == gates
        assert request["task"]["limits"].items() <= plan["limits"].items()
        prepared = turn(intent=intent, targets=task["paths"])
        assert prepared["maestro_plan"] == {k: plan[k] for k in (
            "intent", "waves", "limits", "unsupported", "requires_approval")}
    local, opts = prepare_plan(exe, root, task)
    check_server(opts, False)
    assert local == plan

    for targets in ([], ["unknown.py"], ["other.py"], ["main.py", "main.py"]):
        try:
            turn(targets=targets)
        except ValueError:
            continue
        raise AssertionError("Invalid or optional target accepted")
    # The selected evidence fits, but adding the plan exceeds the available window.
    raw, _ = prepare_turn(exe, root, request, targets=["main.py"])
    tight = dict(request, window_tokens=request["output_tokens"] + len(raw.encode()))
    assert turn(tight, targets=["main.py"]) == direct
    try:
        turn(tight)
    except ValueError:
        pass
    else:
        raise AssertionError("Plan exceeded the input window")
    # Explicit full selection must take precedence over the default.
    raw, _ = prepare_turn(exe, root, dict(request, mode="full"), targets=["main.py"])
    assert not json.loads(raw)["partial"]
    assert not list(root.iterdir())


def check_function_reads(locations, source):
    path = "orders.rs"
    lines = source.splitlines(keepends=True)
    reader = FunctionReader(locations)
    assert reader.read(path, source) == [(1, 1, lines[0]), (3, 5, "".join(lines[2:]))]
    assert reader.read(path, source) == []
    assert reader.read(path, source, 1, 4) == [(2, 2, lines[1])]
    assert reader.read(path, source, 2, 5) == []

    # Authorization is external. History is per path and revision.
    assert reader.read("other.rs", source) == []
    assert reader.read("other.rs", source, 3, 4) == [(3, 4, "".join(lines[2:4]))]
    assert reader.read(path, source.replace("checkout", "cart"), 1, 1) == [(1, 1, lines[0])]

    # A fresh turn may read again. Truncation must not consume unsent lines.
    reader = FunctionReader(locations)
    assert reader.read(path, source, 3, 5, max_chars=len(lines[2]) + 1) == [(3, 3, lines[2])]
    assert reader.read(path, source, 3, 5) == [(4, 5, "".join(lines[3:]))]


def check_symbol_workspace(locations, source):
    tree = {"orders.rs": source, "extra.rs": "fn helper() {\n    work();\n}\n" + "// pad\n" * 160}
    workspace = SymbolWorkspace(locations, tree)
    assert workspace.tool["name"] == "read_symbol"
    call = workspace.dispatch

    def blocked(**args):
        try:
            result = call(args)
        except ValueError:
            return
        assert not any(s in result for s in ("pub fn", "fn checkout", "submit_order();",
                                              "// unrelated", "fn helper", "work();", "// pad"))

    extra = dict(path="extra.rs", first=1, last=3)
    blocked(op="search", terms=["helper"])
    blocked(op="dependency", ranges=[extra])
    for ids in ([], [0], [True], [3], [1, 3]):
        blocked(op="read_symbol", ids=ids)
    first = call(dict(op="read_symbol", ids=[1]))
    assert "pub fn submit_order" in first and "fn checkout" not in first and "// unrelated" not in first
    blocked(op="read_symbol", ids=[1])
    blocked(op="dependency", ranges=[extra])
    blocked(op="dependency", ranges=[dict(path="orders.rs", first=3, last=5)])
    # A dependency hit between two selected items cannot reveal the unread caller.
    hits = call(dict(op="search", terms=["unrelated", "checkout"], paths=["orders.rs"]))
    assert "orders.rs:2:" in hits and "checkout" not in hits and "// unrelated" not in hits
    gap = call(dict(op="dependency", ranges=[dict(path="orders.rs", first=1, last=5)]))
    assert "// unrelated" in gap and "submit_order" not in gap and "checkout" not in gap
    rest = call(dict(op="read_symbol"))
    assert "fn checkout" in rest and "submit_order();" in rest and "pub fn" not in rest
    blocked(op="read_symbol")

    assert "helper" in call(dict(op="search", terms=["helper"], paths=["extra.rs"]))
    blocked(op="dependency", ranges=[dict(extra, last=161)])
    blocked(op="dependency", ranges=[dict(extra, first=2)])
    blocked(op="dependency", ranges=[dict(extra, path="../extra.rs")])
    assert "work();" in call(dict(op="dependency", ranges=[extra]))
    blocked(op="dependency", ranges=[extra])


def check_discovery_route():
    item = dict(path="api.rs", symbol="pay", first=1, last=160,
                line=1, kind="definition", owner="pay")
    ref = dict(item, path="rpc.rs", kind="reference", owner="tools")
    caller = dict(item, path="orders.rs", kind="call", owner="checkout")
    helper = dict(path="util.rs", symbol="limit", first=1, last=1, line=1, for_ids=[2])

    def check(sites, mode, reason, lines, related=(), **kw):
        route = discovery_route(sites, related, **kw)
        assert (route["mode"], route["reason"], route["lines"]) == (mode, reason, lines), route
        if mode == "full":
            assert route["full_tokens"] < route["maestro_tokens"], route
        return route

    check([ref], "maestro", "weak", 160)
    check([item, dict(caller, path="api.rs", first=20, line=20)], "full", "saving", 160)
    check([item, ref], "maestro", "cost", 321, [helper])
    check([item, caller, dict(item, path="other.rs")], "maestro", "cost", 480)
    check([item, dict(caller, owner="pay")], "maestro", "cost", 320)
    check([item, caller], "full", "saving", 320)
    cheap = check([item, caller], "maestro", "cost", 320, history_tokens=1)
    assert cheap["full_tokens"] >= cheap["maestro_tokens"]
    tied = check([item, caller], "maestro", "cost", 320, history_tokens=3 * cheap["packet_tokens"])
    assert tied["full_tokens"] == tied["maestro_tokens"]
    check([item, caller], "full", "saving", 320, history_tokens=3 * cheap["packet_tokens"] + 1)
    check([item, caller], "maestro", "budget", 320, available_tokens=1)
    check([item, ref, caller], "maestro", "budget", 481, [helper])
    check_discovery_costs(item, caller, ref)


def check_discovery_costs(item, caller, ref):
    sites = [item, caller]
    costs = DiscoveryCosts()
    bucket = discovery_route(sites)["bucket"]
    maestro = dict(input_tokens=100, output_tokens=20, cached_input_tokens=0)
    full = dict(input_tokens=90, output_tokens=20, cached_input_tokens=85)
    for _ in range(3):
        costs.record(bucket, "maestro", maestro, passed=True)
        assert discovery_route(sites, costs=costs)["mode"] == "maestro"
        costs.record(bucket, "full", full, passed=True)

    # Cached tokens already count towards input. The learned saving is 120 - 110.
    saved = costs.dump()
    restored = DiscoveryCosts.load(saved)
    route = discovery_route(sites, costs=restored)
    assert (route["mode"], route["maestro_tokens"], route["full_tokens"]) == ("full", 120, 110)
    assert discovery_route(sites, costs=DiscoveryCosts())["mode"] == "maestro"
    assert discovery_route([ref], costs=restored)["mode"] == "maestro"
    assert discovery_route(sites, costs=restored, available_tokens=1)["mode"] == "maestro"
    restored.record(bucket, "full", full, passed=False)
    assert discovery_route(sites, costs=restored)["mode"] == "maestro"
    assert costs.dump() == saved
    for output, expected in ((56, "full"), (59, "maestro"), (60, "maestro"), (64, "maestro")):
        profile = DiscoveryCosts.load(saved)
        profile.record(bucket, "full", dict(full, output_tokens=output), passed=True)
        assert discovery_route(sites, costs=profile)["mode"] == expected
    for _ in range(128):
        profile.record(bucket, "full", full, passed=True)
    assert discovery_route(sites, costs=profile)["reason"] == "insufficient"

    for bad in (dict(full, input_tokens=True), dict(full, cached_input_tokens=91),
                dict(full, output_tokens=-1)):
        try:
            costs.record(bucket, "full", bad, passed=True)
        except ValueError:
            continue
        raise AssertionError("Invalid token usage accepted")
    assert costs.dump() == saved
    try:
        DiscoveryCosts.load("[]")
    except ValueError:
        pass
    else:
        raise AssertionError("Invalid cost profile accepted")


def check_workspace_reuse():
    tree = {"api.rs": "fn pay() {}\n// pay now\n// pay later\n",
            "rpc.rs": 'fn tools() { register("pay"); limit(); }\n',
            "util.rs": "fn limit() {}\n"}
    search = WorkspaceSearch(tree).search
    args = dict(op="search", terms=["pay"], paths=["api.rs"])
    assert "api.rs:1,2: pay" in search(args, seen={("api.rs", 3)})
    assert "api.rs:" not in search(args, seen={("api.rs", 3)})
    assert "api.rs:2: now" in search(dict(args, terms=["now"]))
    assert "api.rs:" not in search(dict(args, terms=["NOW"]))
    reader = WorkspaceSearch(tree)
    query = dict(args, op="overview")
    try:
        reader.overview(dict(query, paths=["../api.rs"]), "catalog")
    except ValueError:
        pass
    else:
        raise AssertionError("Overview accepted an unauthorized path")
    first = reader.overview(query, "catalog", seen={("api.rs", 3)})
    assert first.startswith("catalog\n") and "api.rs:1: fn pay()" in first and "later" not in first
    again = reader.overview(query, "catalog", seen={("api.rs", 3)})
    assert "catalog" not in again and "api.rs:" not in again
    many = WorkspaceSearch({"api.rs": "pay\n" * 91})
    assert "[hit limit" in many.search(args)
    assert many.search(args) == "api.rs:91: pay"
    assert "no unread" in many.search(args)

    item = dict(path="api.rs", symbol="pay", first=1, last=1,
                line=1, kind="definition", owner="pay")
    ref = dict(item, path="rpc.rs", kind="reference", owner="tools")
    helper = dict(path="util.rs", symbol="limit", first=1, last=1, line=1, for_ids=[2])
    ws = SymbolWorkspace([item, ref], tree, related=[helper])
    first = ws.overview()
    assert "fn pay" in first and "fn tools" in first and "fn limit" in first
    again = ws.overview()
    assert "rpc.rs" not in again and "=== " not in again
    assert "=== " not in ws.dispatch(dict(op="read_symbol", ids=[2]))
    assert "=== " not in ws.dispatch(dict(op="read_symbol"))


def check_field_overview():
    tree = {
        "report.rs": "pub struct Shipment {\n    pub tracking_id: String,\n"
                     "    pub destination: Address,\n    pub status: DeliveryStatus,\n}\n",
        "types.rs": "pub enum DeliveryStatus {\n    Pending,\n    Delivered,\n}\n"
                    "pub struct Address {\n    pub city: String,\n}\n",
        "send.rs": "fn dispatch_order() {}\n",
    }
    tree["other.rs"] = tree["report.rs"].replace("Shipment", "Unapproved")
    options = dict(field_query="Report tracking_id, destination and status for each shipment.",
                   field_paths=("report.rs", "types.rs", "send.rs"))
    audit = dict(route={"reason": "weak"}, query=options["field_query"],
                 scan={"files": [{"path": p} for p in options["field_paths"]]})
    assert WorkspaceSearch.field_options({"route": {"reason": "cost"}}) == {}
    reader = WorkspaceSearch(tree, **WorkspaceSearch.field_options(audit))
    args = dict(op="overview", terms=["dispatch"])
    seen = set()
    first = reader.overview(args, "catalog", seen=seen)
    assert "=== report.rs 1-5/" in first and "pub struct Shipment" in first
    assert "pub enum DeliveryStatus" in first and "pub struct Address" in first
    assert "Unapproved" not in first and "send.rs:1: dispatch" in first and "dispatch_order" not in first
    assert seen == {(path, i) for path in ("report.rs", "types.rs")
                    for i in range(1, len(tree[path].splitlines()) + 1)}
    assert "=== " not in reader.overview(args, "catalog", seen=seen)
    assert "no unread" in reader.search(dict(op="search", terms=["city"]), seen=seen)

    weak = WorkspaceSearch(tree, **dict(options, field_query="Report tracking_id and status."))
    assert "=== " not in weak.overview(args, "catalog", seen=set())
    scoped = WorkspaceSearch(tree, **options)
    report = scoped.overview(dict(args, paths=["report.rs"]), "catalog", seen=set())
    assert "pub struct Shipment" in report and "types.rs" not in report
    scoped = WorkspaceSearch(tree, **options)
    narrow = scoped.overview(dict(args, paths=["send.rs"]), "catalog", seen=set())
    assert "fn dispatch_order()" in narrow and "=== " not in narrow
    plain = WorkspaceSearch(tree).overview(args, "catalog", seen=set())
    assert "fn dispatch_order()" in plain and "=== " not in plain

    # The first packet must stay bounded even when several records share fields.
    many = {"data.rs": "".join(tree["report.rs"].replace("Shipment", f"Item{i}") for i in range(10))}
    batch = WorkspaceSearch(many, **dict(options, field_paths=["data.rs"]))
    seen = set()
    try:
        batch.overview(dict(args, terms=[]), "catalog", seen=seen)
    except ValueError:
        assert not seen
    else:
        raise AssertionError("Invalid search committed field blocks")
    result = batch.overview({"op": "overview"}, "catalog", seen=seen)
    assert result.count("pub struct Item") == 6 and len(seen) == 30


def check_search_previews():
    sites = [dict(path="api.rs", symbol="pay", first=1, last=1,
                  line=1, kind="definition", owner="pay")]
    tree = {"api.rs": "fn pay() {}\n// nearby\n", "tests/checkout.rs": "".join(
        f"// row {i}.\n" for i in range(1, 31)),
        "large.rs": "// oversize " + "x" * 4096 + "\n", "setup.toml": "name='preview'\n"}
    ws = SymbolWorkspace(sites, tree)
    ws.overview()
    search = dict(op="search", terms=["row 10.", "row 12."] + [f"missing{i}" for i in range(22)])
    reply = ws.dispatch(search)
    assert reply.count("// row 10.") == 1 and reply.count("// row 12.") == 1
    assert "// row 3." not in reply and "// row 19." not in reply
    assert "no unread" in ws.dispatch(search)
    extra = dict(op="dependency", ranges=[dict(path="tests/checkout.rs", first=1, last=20)])
    body = ws.dispatch(extra)
    assert "// row 1." in body and "// row 20." in body and "// row 10." not in body
    for bad in (extra, dict(search, terms=search["terms"] + ["too many"]), dict(search, paths=["../x"])):
        try:
            ws.dispatch(bad)
        except ValueError:
            continue
        raise AssertionError("Invalid or repeated expansion")
    assert "fn pay" not in ws.dispatch(dict(op="search", terms=["nearby"]))
    for key in ("row", "oversize", "name="):
        assert "=== " not in ws.dispatch(dict(op="search", terms=[key]))
    ws = SymbolWorkspace(sites, tree)
    ws.overview(previews=False)
    assert "=== " not in ws.dispatch(search)
    assert "// row 10." in ws.dispatch(extra)


def check_bundle(exe, root, task):
    root.mkdir()
    tree = {"orders.rs": "pub fn submit_order() { clock::read_time(); }\n",
            "clock.rs": "fn read_time() -> u32 {\n    42\n}\nfn unused() {}\n"}
    for path, text in tree.items():
        (root / path).write_text(text, encoding="utf8")
    preview, _, audit = prepare_discovery(exe, root, task, "submit_order", strategy="auto")
    assert "42" not in preview and "read_time" not in preview
    sites = json.loads(preview)["locations"]
    deps = audit["scan"]["related"]
    assert deps == [dict(path="clock.rs", symbol="read_time", first=1, last=3, line=1, for_ids=[1])]
    ws = SymbolWorkspace(sites, tree, related=deps)
    packet = ws.overview()
    assert "pub fn submit_order" in packet and "42" in packet and "unused" not in packet
    assert "=== " not in ws.overview() and "=== " not in ws.dispatch(dict(op="read_symbol"))
    for bad in (dict(path="../clock.rs"), dict(for_ids=[True]), dict(last=50), dict(symbol="unseen")):
        try:
            SymbolWorkspace(sites, tree, related=[dict(deps[0], **bad)])
        except ValueError:
            continue
        raise AssertionError("Invalid dependency accepted")
    (root / "clock.rs").write_text("fn read_time() { let password = \"secret\"; }", encoding="utf8")
    _, _, audit = prepare_discovery(exe, root, task, "submit_order", strategy="auto")
    assert not audit["scan"]["related"]


def check_codex_route(exe, root, task):
    # Synthetic host evidence, never an installed catalog or a real provider call.
    models = root.parent / "test-models.toml"
    def offer(name, effort, price):
        trials = f"{{samples=12,passed=12,micros={price},max_bytes=4096}}"
        return (f'[[offer]]\nid="{name}"\nclient="codex"\nmodel="{name}"\neffort="{effort}"\n'
                f'executor={trials}\nsecurity_reviewer={trials}\n')

    models.write_text('schema=1\nbaseline="strong"\n' + offer("strong", "high", 1000)
                      + offer("fast", "low", 500), encoding="utf8")
    args, route = codex_route(exe, root, task, models, 4096)
    assert args == ["--model", "fast", "--effort", "low"] and route["reason"] == "measured"
    args, route = codex_route(exe, root, task, models, 4097)
    assert args == ["--model", "strong", "--effort", "high"] and route["reason"] == "outside_measured_size"
    models.write_text('schema=1\nbaseline="strong"\n' + offer("strong", "high", 1000).replace('"codex"', '"agy"'),
                      encoding="utf8")
    try:
        codex_route(exe, root, task, models, 100)
    except ValueError:
        return
    raise AssertionError("Non-Codex offer accepted")


def check_local_discovery(exe, root):
    root.mkdir()
    task = dict(id="local", revision="r1", intent="review", paths=[])
    check_bundle(exe, root.parent / "bundle", task)
    check_codex_route(exe, root, task)
    plan, expected = prepare_plan(exe, root, task)
    plain = {"maestro_plan": model_plan(plan)}

    def check(query, **kw):
        raw, opts, audit = prepare_discovery(exe, root, task, query, strategy="auto", **kw)
        check_server(opts, False)
        assert opts == expected and {"excerpts", "locations"}.isdisjoint(audit["scan"])
        return json.loads(raw), audit

    empty, audit = check("balance")
    assert empty == plain and audit["route"]["mode"] == "maestro"
    assert not audit["candidates"] and not audit["scan"]["related"]
    source = "// note\r\n" * 9 + "pub fn close_ledger() { settle(); } // private note\r\n" + "// ok\r\n" * 18
    (root / "entry.rs").write_bytes(source.encode())
    (root / "leak.rs").write_text('fn close_ledger() { let password = "sample"; }', encoding="utf8")
    (root / "tests").mkdir()
    (root / "tests/check.rs").write_text("fn close_ledger() {}", encoding="utf8")
    raw, opts, audit = prepare_discovery(exe, root, task, "close_ledger")
    assert json.loads(raw) == plain and opts == expected
    assert audit["route"]["mode"] == "maestro" and audit["route"]["reason"] == "default"
    assert not audit["candidates"] and not audit["scan"]["related"]
    packet, audit = check("close_ledger")
    assert audit["candidates"] == ["entry.rs"] and audit["scan"]["coverage_warning"]
    route = audit["route"]
    assert (route["mode"], route["reason"], route["lines"]) == ("full", "saving", 1)
    # Exact packet shape excludes signatures, bodies, comments and other scan metadata.
    definition = dict(path="entry.rs", symbol="close_ledger", line=10, kind="definition",
                      first=10, last=10, owner="close_ledger")
    assert packet == {**plain, "locations": [definition]}
    # Passing the profile changes the decision without exposing history in the packet.
    costs = DiscoveryCosts()
    fallback, learned = check("close_ledger", costs=costs)
    assert fallback == plain and learned["route"]["reason"] == "insufficient"
    for _ in range(3):
        for mode, tokens in (("maestro", 1300), ("full", 900)):
            costs.record(route["bucket"], mode, dict(input_tokens=tokens, output_tokens=100), passed=True)
    measured, learned = check("close_ledger", costs=costs)
    assert measured == packet and learned["route"]["full_tokens"] == 1000
    fallback, audit = check("close_ledger", history_tokens=1)
    assert fallback == plain and audit["route"]["reason"] == "cost"
    assert check("ledger")[0] == plain  # one weak match
    for name in ("one", "two", "three"):
        (root / (name + ".rs")).write_text("fn close_ledger() {}", encoding="utf8")
    assert check("close_ledger")[0] == plain  # four interchangeable candidates

    source = "pub fn submit_order() {}\r\n// unrelated\r\nfn checkout() {\r\n    submit_order();\r\n}\r\n"
    (root / "orders.rs").write_bytes(source.encode())
    packet, audit = check("submit_order")
    assert audit["candidates"] == ["orders.rs"]
    assert packet == {**plain, "locations": [
        dict(path="orders.rs", symbol="submit_order", line=1, kind="definition",
             first=1, last=1, owner="submit_order"),
        dict(path="orders.rs", symbol="submit_order", line=4, kind="call",
             first=3, last=5, owner="checkout"),
    ]}
    check_function_reads(packet["locations"], source)
    check_symbol_workspace(packet["locations"], source)

    for change in (dict(paths=["entry.rs"]), dict(intent="publish")):
        try:
            prepare_discovery(exe, root, dict(task, **change), "close_ledger",
                              strategy="auto")
        except ValueError:
            continue
        raise AssertionError("Discovery accepted an explicit or privileged scope")
    try:
        check("ledger", window_tokens=10, output_tokens=9)
    except ValueError:
        pass
    else:
        raise AssertionError("Fallback ignored the available window")


def check_discovery(exe, codex, root, env):
    # Exercise the exact per-turn overrides without starting a model turn.
    task = dict(id="check", revision="r1", intent="review", paths=["cart.py"])
    for repository in (False, True):
        _, options = prepare_plan(exe, root, task, repository=repository)
        with closing(Host(codex, root, env, options=options)) as host:
            host.start()
            tid = host.call("thread/start", cwd=str(root), approvalPolicy="on-request",
                            sandbox="read-only", ephemeral=True)["thread"]["id"]
            rows = host.call("mcpServerStatus/list", threadId=tid, detail="toolsAndAuthOnly")["data"]
            visible = {name for row in rows if row["name"] == "nisaba_v2" for name in row["tools"]}
            assert visible == ({"nisaba_doctor", "nisaba_repo"} if repository else set())
            assert not any(event.startswith("turn/") for event in host.events)


def exercise(exe, codex, base):
    root = base / "workspace"
    root.mkdir()
    check_routing(exe, root)
    check_local_discovery(exe, base / "discovery")
    env = env_for(base, root)
    marker = base / "cut"
    args = ["-I", "-B", str(here), "--cut", str(exe), str(marker)]
    with (Path(env["CODEX_HOME"]) / "config.toml").open("a", encoding="utf8") as f:
        f.write(f'\n[mcp_servers.nisaba_v2]\ncommand = {json.dumps(sys.executable)}\n')
        f.write(f'args = {json.dumps(args)}\ncwd = {json.dumps(str(root))}\n')
    check_discovery(exe, codex, root, env)
    assert not marker.exists()
    with ExitStack() as stack:
        sessions = []

        def connect():
            host = stack.enter_context(closing(Host(codex, root, env)))
            host.start()
            tid = host.call("thread/start", cwd=str(root), approvalPolicy="on-request",
                            sandbox="read-only", ephemeral=True)["thread"]["id"]
            rows = host.call("mcpServerStatus/list", threadId=tid, detail="toolsAndAuthOnly")["data"]
            tools = next(s["tools"] for s in rows if s["name"] == "nisaba_v2")
            assert {"nisaba_doctor", "nisaba_context", "nisaba_repo"} <= tools.keys()
            assert not {"nisaba_plan", "nisaba_simulate"} & tools.keys()
            sessions.append(host)
            return host.rpc, tid

        client = NisabaClient(connect, compact_server=True)
        assert client.read("doctor", {})["ready"] and marker.exists() and len(sessions) == 2
        files = {"payment.py": 'import importlib\ncalc = importlib.import_module("rounding")\n',
                 "rounding.py": "def cents(n): return n // 10\n", "other.py": "def draw(): pass\n",
                 "trace.log": "INFO dispatched ok\n" * 300 + "WARN refund mismatch\n" + "DEBUG stage\n" * 130}
        req = sample("payment refund", files, ["rounding.py", "other.py"])
        packet = client.prepare(req)
        evidence = {row["path"]: row for row in json.loads(packet)["evidence"]}
        assert evidence.keys() == {"payment.py", "rounding.py", "trace.log"}
        assert "".join(c["text"] * c.get("repeat", 1) for c in evidence["trace.log"]["chunks"]) == files["trace.log"]
        assert client.read("review", {"objective": "check", "files": {"a.py": "ğ" * 4096}})["execution"] is False
        for name in ("auth.py", "payment.py"):
            (root / name).write_text("def refund(): pass\n", encoding="utf8")
        scan = client.read("repo", {"op": "scan", "query": "refund"})
        assert scan["coverage_warning"] and scan["indexed"] == 1 and "auth.py" not in json.dumps(scan)
        assert len(sessions) == 2 and not any(e.startswith("turn/") for s in sessions for e in s.events)
        print(json.dumps(dict(connections=len(sessions), recovered=True, model_turns=0,
                              context_bytes=len(packet.encode()), coverage_warning=True)))


if __name__ == "__main__":
    if sys.argv[1] == "--cut":
        cut_once(sys.argv[2], Path(sys.argv[3]))
    else:
        negative_checks()
        check_discovery_route()
        check_workspace_reuse()
        check_field_overview()
        check_search_previews()
        with TemporaryDirectory() as tmp:
            exercise(Path(sys.argv[1]).resolve(strict=True), sys.argv[2], Path(tmp))
