//! Choose a model and effort for each planned read. Offline and advisory: the host
//! owns the catalog, starts any client and pays for it. A cheaper offer needs its own
//! recorded trials. Extends the useful-team rule in plan.rs from workers to models.
use super::*;
use std::path::Path;

const MIN_SAMPLES: u32 = 10;
const MAX_OFFERS: usize = 16;
const MAX_INPUT: u32 = 262_144;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Client {
    Codex,
    Claude,
    Agy,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Effort {
    Low,
    Medium,
    High,
    Xhigh,
    Max,
}

/// Results of running one offer on cases with known answers for one role.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Trials {
    pub samples: u32,
    pub passed: u32,
    /// Mean reported cost of one call in millionths of a US dollar.
    pub micros: u64,
    /// Largest input in the trials. Results do not carry over to larger tasks.
    pub max_bytes: u32,
}

impl Trials {
    // Same shape as Measurement::useful. No loss in pass rate and at least 10% cheaper.
    fn replaces(&self, baseline: &Self, min_samples: u32) -> bool {
        self.samples >= min_samples
            && baseline.samples >= MIN_SAMPLES
            && self.passed > 0
            && u64::from(self.passed) * u64::from(baseline.samples)
                >= u64::from(baseline.passed) * u64::from(self.samples)
            && u128::from(self.micros) * 10 <= u128::from(baseline.micros) * 9
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Offer {
    pub id: String,
    pub client: Client,
    pub model: String,
    pub effort: Effort,
    #[serde(default)]
    pub executor: Option<Trials>,
    #[serde(default)]
    pub security_reviewer: Option<Trials>,
}

impl Offer {
    fn trials(&self, role: Role) -> Option<&Trials> {
        match role {
            Role::Executor => self.executor.as_ref(),
            Role::SecurityReviewer => self.security_reviewer.as_ref(),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Catalog {
    pub schema: V1,
    /// The offer to use whenever the evidence for a cheaper one is missing.
    pub baseline: String,
    #[serde(rename = "offer")]
    pub offers: Vec<Offer>,
}

impl Catalog {
    pub fn parse(bytes: &[u8]) -> Result<Self> {
        let text = std::str::from_utf8(bytes).map_err(|_| Error::Invalid)?;
        let catalog: Self = toml::from_str(text).map_err(|_| Error::Invalid)?;
        catalog.validate()?;
        Ok(catalog)
    }

    fn validate(&self) -> Result<()> {
        require((1..=MAX_OFFERS).contains(&self.offers.len()), Error::Limit)?;
        let mut seen = std::collections::BTreeSet::new();
        for offer in &self.offers {
            // A model name reaches a command line. Never accept something that reads as a flag.
            require(
                plan::label(&offer.id)
                    && plan::label(&offer.model)
                    && seen.insert(&offer.id)
                    && !(offer.client == Client::Codex && offer.effort == Effort::Max),
                Error::Invalid,
            )?;
            for trials in [&offer.executor, &offer.security_reviewer]
                .into_iter()
                .flatten()
            {
                require(
                    (1..=1_000_000).contains(&trials.samples)
                        && trials.passed <= trials.samples
                        && trials.micros > 0
                        && (1..=MAX_INPUT).contains(&trials.max_bytes),
                    Error::Invalid,
                )?;
            }
        }
        require(seen.contains(&self.baseline), Error::Invalid)
    }

    /// Read a catalog the host keeps outside the workspace. A project under review
    /// must not decide which model reads it or what that costs.
    pub(crate) fn load(path: &Path, workspace: &Path) -> Result<Self> {
        require(path.is_absolute(), Error::Denied)?;
        require(
            !path.canonicalize()?.starts_with(workspace.canonicalize()?),
            Error::Denied,
        )?;
        Self::parse(&crate::files::read(path, 65536)?)
    }

    pub(crate) fn only_baseline(&self) -> Self {
        Self {
            offers: vec![self.baseline().clone()],
            ..self.clone()
        }
    }

    fn baseline(&self) -> &Offer {
        self.offers
            .iter()
            .find(|offer| offer.id == self.baseline)
            .expect("validated baseline")
    }
}

#[derive(Debug, Serialize)]
pub struct ModelCall {
    pub roles: Vec<Role>,
    pub offer: String,
    pub client: Client,
    pub model: String,
    pub effort: Effort,
    pub expected_micros: Option<u64>,
    /// Use once if the call fails or returns nothing that can be checked.
    pub fallback: Option<String>,
}

#[derive(Debug, Serialize)]
pub struct Routing {
    pub schema: V1,
    pub job_id: String,
    pub binding: String,
    pub calls: Vec<ModelCall>,
    /// Steps that need no model: planning, evidence checks and merging.
    pub local: Vec<Role>,
    /// Steps that stay with the host and its approval.
    pub host: Vec<Role>,
    pub reason: &'static str,
    pub input_bytes: u32,
    pub expected_micros: Option<u64>,
    pub baseline_micros: Option<u64>,
}

/// Pick the cheapest set of calls whose recorded trials cover every role.
/// One call can cover several roles, so two cheap calls are not always cheaper than one.
pub fn route(plan: &Plan, catalog: &Catalog, input_bytes: u32) -> Result<Routing> {
    require((1..=MAX_INPUT).contains(&input_bytes), Error::Limit)?;
    // Embedders may construct the public structs without going through TOML.
    catalog.validate()?;
    let of = |wanted: fn(&Step) -> bool| {
        plan.steps
            .iter()
            .filter(|step| wanted(step))
            .map(|step| step.node.role)
            .collect::<Vec<_>>()
    };
    let roles = of(|step| {
        !step.requires_approval && matches!(step.node.role, Role::Executor | Role::SecurityReviewer)
    });
    require(!roles.is_empty(), Error::Unsupported)?;
    let host = of(|step| step.requires_approval);
    let local = of(|step| {
        !step.requires_approval
            && !matches!(step.node.role, Role::Executor | Role::SecurityReviewer)
    });

    let base = catalog.baseline();
    // One call covers all roles, so compare whole calls and not a share per role.
    let price = |offer: &Offer, roles: &[Role]| {
        roles
            .iter()
            .map(|role| offer.trials(*role).map(|t| t.micros))
            .collect::<Option<Vec<_>>>()
            .and_then(|costs| costs.into_iter().max())
    };
    let equal = |offer: &Offer, role: Role, bytes: u32, min_samples: u32| match (
        offer.trials(role),
        base.trials(role),
    ) {
        (Some(own), Some(reference)) => {
            bytes <= own.max_bytes
                && bytes <= reference.max_bytes
                && own.replaces(reference, min_samples)
        }
        _ => false,
    };
    let baseline_micros = price(base, &roles);

    let total = |set: &[(&Offer, Vec<Role>)]| {
        set.iter().try_fold(0_u64, |sum, (offer, roles)| {
            sum.checked_add(price(offer, roles)?)
        })
    };

    // At most two read roles exist, so a set is one shared call or one call per role.
    let mut offers: Vec<_> = catalog.offers.iter().collect();
    offers.sort_by(|a, b| a.id.cmp(&b.id));
    let cheapest = |bytes: u32, min_samples: u32| {
        let mut sets = vec![];
        for &first in &offers {
            if roles
                .iter()
                .all(|role| equal(first, *role, bytes, min_samples))
            {
                sets.push(vec![(first, roles.clone())]);
            }
            for &second in &offers {
                if let [a, b] = roles[..]
                    && first.id != second.id
                    && equal(first, a, bytes, min_samples)
                    && equal(second, b, bytes, min_samples)
                {
                    sets.push(vec![(first, vec![a]), (second, vec![b])]);
                }
            }
        }
        sets.into_iter()
            .filter_map(|set| Some((total(&set)?, set)))
            .min_by_key(|(cost, set)| (*cost, set.len()))
            // Two cheap calls together can still cost as much as the single strong one.
            .filter(|(cost, _)| {
                baseline_micros.is_some_and(|base| u128::from(*cost) * 10 <= u128::from(base) * 9)
            })
    };
    let best = cheapest(input_bytes, MIN_SAMPLES);
    let reason = if best.is_some() {
        "measured"
    } else if roles
        .iter()
        .any(|r| base.trials(*r).is_none_or(|t| t.samples < MIN_SAMPLES))
    {
        "baseline_not_measured"
    } else if cheapest(input_bytes, 1).is_some() {
        "insufficient_samples"
    } else if cheapest(0, MIN_SAMPLES).is_some() {
        // The evidence would do for a smaller task.
        "outside_measured_size"
    } else {
        "no_cheaper_equal"
    };
    let chosen = best.map_or_else(|| vec![(base, roles.clone())], |(_, set)| set);
    let expected_micros = total(&chosen);
    let calls: Vec<_> = chosen
        .into_iter()
        .map(|(offer, roles)| ModelCall {
            expected_micros: price(offer, &roles),
            roles,
            offer: offer.id.clone(),
            client: offer.client,
            model: offer.model.clone(),
            effort: offer.effort,
            fallback: (offer.id != base.id).then(|| base.id.clone()),
        })
        .collect();
    let binding = digest(&("maestro-route-v1", &plan.binding, catalog, input_bytes))?;
    Ok(Routing {
        schema: V1,
        job_id: plan.job_id.clone(),
        binding,
        calls,
        local,
        host,
        reason,
        input_bytes,
        expected_micros,
        baseline_micros,
    })
}
