//! Routing needs recorded trials. Without them the strong baseline keeps the work.
use nisaba_core::{Core, Error, Result, maestro::*};
use serde_json::{Value, json};
use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::atomic::{AtomicU32, Ordering},
};

struct Folder(PathBuf);
impl Folder {
    fn new() -> Self {
        static NEXT: AtomicU32 = AtomicU32::new(0);
        let path = std::env::temp_dir().join(format!(
            "nisaba-route-{}-{}-İş",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir_all(path.join("project")).unwrap();
        Self(path)
    }
    fn project(&self) -> PathBuf {
        self.0.join("project")
    }
    fn catalog(&self, text: &str) -> PathBuf {
        let path = self.0.join("models.toml");
        fs::write(&path, text).unwrap();
        path
    }
}
impl Drop for Folder {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

fn trials(samples: u32, passed: u32, micros: u64) -> Option<Trials> {
    Some(Trials {
        samples,
        passed,
        micros,
        max_bytes: 10_000,
    })
}
fn offer(id: &str, executor: Option<Trials>, security_reviewer: Option<Trials>) -> Offer {
    Offer {
        id: id.into(),
        client: Client::Claude,
        model: format!("model-{id}"),
        effort: Effort::Medium,
        executor,
        security_reviewer,
    }
}
fn catalog(offers: Vec<Offer>) -> Catalog {
    let mut all = vec![offer("strong", trials(12, 11, 1000), trials(12, 11, 1000))];
    all.extend(offers);
    Catalog {
        schema: Default::default(),
        baseline: "strong".into(),
        offers: all,
    }
}
fn planned(intent: Intent) -> Plan {
    let folder = Folder::new();
    let task = Task {
        id: "route-1".into(),
        revision: "r1".into(),
        intent,
        paths: vec!["src/main.rs".into()],
        limits: Limits::default(),
    };
    let core = Core::open(&folder.project()).unwrap();
    plan(&core, &task, &Profile::offline()).unwrap()
}
fn picks(models: &Catalog, bytes: u32) -> (Vec<(String, Vec<Role>)>, &'static str) {
    let r = route(&planned(Intent::Review), models, bytes).unwrap();
    let calls = r.calls.into_iter().map(|c| (c.offer, c.roles)).collect();
    (calls, r.reason)
}
const BOTH: [Role; 2] = [Role::Executor, Role::SecurityReviewer];

#[test]
fn cheaper_offers_need_enough_trials_equal_quality_and_a_real_saving() {
    let strong = vec![("strong".to_string(), BOTH.to_vec())];
    for (samples, passed, micros) in [(9, 9, 10), (12, 10, 10), (12, 0, 10), (12, 12, 901)] {
        let t = trials(samples, passed, micros);
        assert_eq!(
            picks(&catalog(vec![offer("small", t, t)]), 5000),
            (
                strong.clone(),
                if samples < 10 {
                    "insufficient_samples"
                } else {
                    "no_cheaper_equal"
                }
            ),
            "{samples} {passed} {micros}"
        );
    }
    let t = trials(12, 11, 900);
    let models = catalog(vec![offer("small", t, t)]);
    assert_eq!(
        picks(&models, 10_000),
        (vec![("small".into(), BOTH.to_vec())], "measured")
    );
    // Trials say nothing about a larger input or about another role.
    assert_eq!(
        picks(&models, 10_001),
        (strong.clone(), "outside_measured_size")
    );
    let mut narrow = models.clone();
    narrow.offers[1].executor.as_mut().unwrap().max_bytes = 100;
    assert_eq!(picks(&narrow, 5000).1, "outside_measured_size");
    assert_eq!(
        picks(&catalog(vec![offer("small", t, None)]), 5000),
        (strong.clone(), "no_cheaper_equal")
    );
    let mut blank = models.clone();
    blank.offers[0].executor = None;
    assert_eq!(picks(&blank, 5000), (strong, "baseline_not_measured"));
}

#[test]
fn one_shared_call_competes_with_separate_calls() {
    let good = |micros| trials(12, 12, micros);
    let weak = |micros| trials(12, 3, micros);
    let split = catalog(vec![
        offer("bugs", good(100), weak(100)),
        offer("safety", weak(50), good(50)),
        offer("general", good(400), good(400)),
    ]);
    assert_eq!(
        picks(&split, 5000).0,
        vec![
            ("bugs".into(), vec![Role::Executor]),
            ("safety".into(), vec![Role::SecurityReviewer])
        ]
    );
    // The shared call wins once it costs no more than the pair.
    let shared = catalog(vec![
        offer("bugs", good(100), weak(100)),
        offer("safety", weak(50), good(50)),
        offer("general", good(150), good(150)),
    ]);
    assert_eq!(
        picks(&shared, 5000).0,
        vec![("general".into(), BOTH.to_vec())]
    );
    // The size limit is also reported when only a pair of calls would qualify.
    assert_eq!(picks(&split, 10_001).1, "outside_measured_size");
    // Each call saves 10%, but both together cost more than the baseline.
    let pair = catalog(vec![
        offer("bugs", good(600), weak(600)),
        offer("safety", weak(600), good(600)),
    ]);
    assert_eq!(picks(&pair, 5000).1, "no_cheaper_equal");
}

#[test]
fn local_and_approved_steps_are_never_sent_to_a_model() {
    let t = trials(12, 12, 10);
    let models = catalog(vec![offer("small", t, t)]);
    let review = route(&planned(Intent::Review), &models, 5000).unwrap();
    assert_eq!(
        review.local,
        [Role::Planner, Role::Verifier, Role::Reviewer]
    );
    assert!(review.host.is_empty());
    assert_eq!(review.calls[0].fallback.as_deref(), Some("strong"));
    assert_eq!(
        (review.expected_micros, review.baseline_micros),
        (Some(10), Some(1000))
    );
    let inspect = route(&planned(Intent::Inspect), &models, 5000).unwrap();
    assert_eq!(inspect.calls[0].roles, [Role::Executor]);
    assert!(inspect.local.is_empty());
    let change = route(&planned(Intent::Change), &models, 5000).unwrap();
    assert_eq!(change.host, [Role::BuildFix]);
    let publish = route(&planned(Intent::Publish), &models, 5000).unwrap();
    assert_eq!(publish.host, [Role::Reviewer]);
    // The baseline has nothing stronger to fall back to.
    let strong = route(&planned(Intent::Review), &catalog(vec![]), 5000).unwrap();
    assert_eq!(strong.calls[0].fallback, None);
}

#[test]
fn binding_covers_the_catalog_and_the_measured_size() {
    let plan = planned(Intent::Review);
    let t = trials(12, 12, 10);
    let models = catalog(vec![offer("small", t, t)]);
    let bind = |models: &Catalog, bytes| route(&plan, models, bytes).unwrap().binding;
    let first = bind(&models, 5000);
    assert_eq!(first, bind(&models, 5000));
    assert_ne!(first, bind(&models, 5001));
    assert_ne!(first, bind(&catalog(vec![]), 5000));
    for bytes in [0, 262_145] {
        assert_eq!(route(&plan, &models, bytes).err(), Some(Error::Limit));
    }
}

const VALID: &str = r#"
schema = 1
baseline = "strong"
[[offer]]
id = "strong"
client = "claude"
model = "claude-opus-5-6"
effort = "high"
executor = { samples = 12, passed = 12, micros = 1000, max_bytes = 9000 }
security_reviewer = { samples = 12, passed = 12, micros = 1000, max_bytes = 9000 }
[[offer]]
id = "small"
client = "claude"
model = "claude-haiku-5-5"
effort = "low"
executor = { samples = 12, passed = 12, micros = 30, max_bytes = 9000 }
security_reviewer = { samples = 12, passed = 12, micros = 30, max_bytes = 9000 }
"#;

#[test]
fn codex_routes_model_and_effort_together_only_with_evidence() {
    let text = VALID.replace("claude", "codex");
    let mut models = Catalog::parse(text.as_bytes()).unwrap();
    let plan = planned(Intent::Review);
    let measured = route(&plan, &models, 500).unwrap();
    assert_eq!(measured.calls.len(), 1);
    let call = &measured.calls[0];
    assert_eq!(call.client, Client::Codex);
    assert_eq!(call.model, models.offers[1].model);
    assert_eq!(call.effort, Effort::Low);

    models.offers[0].executor = trials(9, 9, 1000);
    let fallback = route(&plan, &models, 500).unwrap();
    assert_eq!(fallback.reason, "baseline_not_measured");
    assert_eq!(fallback.calls[0].effort, Effort::High);
    assert!(fallback.calls[0].fallback.is_none());

    models.offers[0].effort = Effort::Max;
    assert_eq!(route(&plan, &models, 500).err(), Some(Error::Invalid));
    assert!(Catalog::parse(text.replace("high", "max").as_bytes()).is_err());
    assert!(Catalog::parse(text.replace("high", "xhigh").as_bytes()).is_ok());
}

#[test]
fn malformed_catalogs_are_refused() {
    assert!(Catalog::parse(VALID.as_bytes()).is_ok());
    for (from, to) in [
        ("schema = 1", "schema = 2"),
        ("baseline = \"strong\"", "baseline = \"missing\""),
        ("id = \"small\"", "id = \"strong\""),
        ("client = \"claude\"", "client = \"shell\""),
        ("claude-haiku-5-5", "--dangerously-skip-permissions"),
        ("claude-haiku-5-5", "x & calc"),
        ("effort = \"low\"", "effort = \"minimal\""),
        ("effort = \"low\"", "effort = \"low\"\ncommand = \"x\""),
        ("passed = 12, micros = 30", "passed = 13, micros = 30"),
        (
            "samples = 12, passed = 12, micros = 30",
            "samples = 0, passed = 0, micros = 30",
        ),
        ("micros = 30", "micros = 0"),
        (
            "micros = 30, max_bytes = 9000",
            "micros = 30, max_bytes = 262145",
        ),
    ] {
        assert!(VALID.contains(from), "{from}");
        let text = VALID.replacen(from, to, 1);
        assert!(Catalog::parse(text.as_bytes()).is_err(), "{to}");
    }
}

fn ask(core: &Core, value: Value) -> Result<Value> {
    core.route(&serde_json::to_vec(&value)?, false, &core.budget())
}
#[test]
fn the_project_cannot_supply_or_change_the_catalog() {
    let folder = Folder::new();
    let project = folder.project();
    let request = json!({"id":"r","revision":"1","intent":"review","input_bytes":4000});
    let plain = Core::open(&project).unwrap();
    assert_eq!(ask(&plain, request.clone()), Err(Error::Denied));
    let inside = project.join("models.toml");
    fs::write(&inside, VALID).unwrap();
    for path in [inside.as_path(), Path::new("models.toml")] {
        let core = Core::open(&project).unwrap();
        assert_eq!(core.with_models(path).err(), Some(Error::Denied));
    }
    let core = plain.with_models(&folder.catalog(VALID)).unwrap();
    let routed = ask(&core, request.clone()).unwrap();
    assert_eq!(routed["calls"][0]["model"], "claude-haiku-5-5");
    assert_eq!(routed["calls"][0]["effort"], "low");
    assert_eq!(routed["reason"], "measured");
    let strongest = core
        .route(&serde_json::to_vec(&request).unwrap(), true, &core.budget())
        .unwrap();
    assert_eq!(strongest["calls"][0]["offer"], "strong");
    assert!(strongest["calls"][0]["fallback"].is_null());
    for (key, value) in [
        ("model", json!("claude-opus-5-6")),
        ("effort", json!("max")),
        ("catalog", json!("C:/other.toml")),
        ("input_bytes", json!(-1)),
        ("input_bytes", json!("4000")),
    ] {
        let mut changed = request.clone();
        changed[key] = value;
        assert_eq!(ask(&core, changed), Err(Error::Invalid), "{key}");
    }
}

#[test]
fn the_tool_is_hidden_until_a_catalog_is_granted() {
    let folder = Folder::new();
    let models = folder.catalog(VALID);
    let session = |flags: &[&str]| {
        let mut child = Command::new(env!("CARGO_BIN_EXE_nisaba"))
            .args(["mcp", "--stdio", "--workspace"])
            .arg(folder.project())
            .args(flags)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let input = [
            json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}),
            json!({"jsonrpc":"2.0","method":"notifications/initialized"}),
            json!({"jsonrpc":"2.0","id":2,"method":"tools/list"}),
            json!({"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"nisaba_route",
                "arguments":{"id":"r","revision":"1","intent":"review","input_bytes":4000}}}),
        ];
        let text: String = input.iter().map(|v| format!("{v}\n")).collect();
        std::io::Write::write_all(&mut child.stdin.take().unwrap(), text.as_bytes()).unwrap();
        let out = child.wait_with_output().unwrap();
        assert!(out.status.success());
        String::from_utf8(out.stdout)
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str::<Value>(line).unwrap())
            .collect::<Vec<_>>()
    };
    let closed = session(&[]);
    assert!(!closed[1].to_string().contains("nisaba_route"));
    assert!(closed[2]["error"].is_object());
    let open = session(&["--models", models.to_str().unwrap()]);
    let tools = open[1]["result"]["tools"].as_array().unwrap();
    let tool = tools.iter().find(|t| t["name"] == "nisaba_route").unwrap();
    assert_eq!(tool["annotations"]["readOnlyHint"], true);
    let text = open[2]["result"]["content"][0]["text"].as_str().unwrap();
    let reply: Value = serde_json::from_str(text).unwrap();
    assert_eq!(reply["calls"][0]["offer"], "small");
    assert_eq!(reply["local"], json!(["planner", "verifier", "reviewer"]));
}
