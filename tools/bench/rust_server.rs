//! Benchmark HTTP server for Rust Crucible, matching `tools/bench/blood_src/`
//! identically: same pre-seeded 100 cities, same ~100 KB forecast document on
//! `c-00000100`, same ServiceLog::errors_only() with no log subscriber, same
//! pinned RS256 JWKS verifier (`weather-auth`), and same `streams` handler.
#![allow(dead_code, deprecated, unused_imports)]

use std::collections::BTreeMap;
use std::io::Write;
use std::sync::{Arc, Mutex};

use chrono::{TimeZone, Utc};
use crucible_auth::{AuthenticatorChain, IssuerConfig, JwtAuthenticator};
use crucible_server_runtime_rust::mcp::McpConfig;
use crucible_server_runtime_rust::middlewares::ServiceLog;
use crucible_server_runtime_rust::validate::Rejection;
use crucible_server_runtime_rust::{
    Crucible, EventStream, ExceptionTranslator, Hook, InvokeProtocol, JsonProtocol,
    OperationAwareMiddleware, OperationJob, WithContext, host,
};
use futures_util::stream;
use serde_json::{Value, json};
use weather_service::weather::{
    self, CitySummary, ConflictError, CreateCityInput, CreateCityOperation, CreateCityOutput,
    GetCityInput, GetCityOperation, GetCityOutput, GetCityPhotoInput, GetCityPhotoOperation,
    GetCityPhotoOutput, ListCitiesInput, ListCitiesOperation, ListCitiesOutput, NotFoundError,
    PhotoSummary, PingOperation, PutCityPhotoInput, PutCityPhotoOperation, PutCityPhotoOutput, Sky,
    StatusInput, StatusOperation, StatusOutput, ThrottlingError,
};
use weather_service::{NameTaken, NewCity, StoredPhoto};

const SEED_COUNT: usize = 100;
const LARGE_CITY_ID: &str = "c-00000100";
const FORECAST_ENTRIES: usize = 1000;
const THUMBNAIL: usize = 8;

mod stream_model {
    include!(concat!(env!("OUT_DIR"), "/versioned_stream.rs"));
}

struct SeededStore {
    state: Mutex<Memory>,
}

struct Memory {
    cities: BTreeMap<String, CitySummary>,
    names: BTreeMap<String, String>,
    tokens: BTreeMap<String, String>,
    photos: BTreeMap<String, StoredPhoto>,
    forecasts: BTreeMap<String, BTreeMap<Sky, Value>>,
    next_id: u64,
}

impl SeededStore {
    fn new() -> Self {
        let mut cities = BTreeMap::new();
        let mut names = BTreeMap::new();
        let mut tokens = BTreeMap::new();
        let fixed = Utc.timestamp_opt(1_790_856_000, 0).single().unwrap();
        for n in 0..SEED_COUNT {
            let id = format!("c-{:08}", n + 1);
            let name = format!("city-{n}");
            let token = format!("token-{n}");
            let summary = CitySummary {
                id: id.clone(),
                name: name.clone(),
                population: n as i64,
                updated_at: Some(fixed),
                created_at: Some(fixed),
            };
            cities.insert(id.clone(), summary);
            names.insert(name, id.clone());
            tokens.insert(token, id);
        }
        let mut forecasts = BTreeMap::new();
        let mut days = BTreeMap::new();
        days.insert(Sky::Clear, large_forecast_doc());
        forecasts.insert(LARGE_CITY_ID.to_owned(), days);
        Self {
            state: Mutex::new(Memory {
                cities,
                names,
                tokens,
                photos: BTreeMap::new(),
                forecasts,
                next_id: SEED_COUNT as u64,
            }),
        }
    }

    fn get(&self, id: &str) -> Option<CitySummary> {
        self.state.lock().unwrap().cities.get(id).cloned()
    }

    fn forecast(&self, id: &str) -> Option<BTreeMap<Sky, Value>> {
        self.state.lock().unwrap().forecasts.get(id).cloned()
    }

    fn create(&self, city: NewCity, token: Option<&str>) -> Result<CitySummary, NameTaken> {
        let mut m = self.state.lock().unwrap();
        if let Some(id) = token.and_then(|t| m.tokens.get(t)).cloned() {
            return Ok(m.cities[&id].clone());
        }
        if m.names.contains_key(&city.name) {
            return Err(NameTaken(city.name));
        }
        m.next_id += 1;
        let id = format!("c-{:08}", m.next_id);
        let now = Utc::now();
        let created = CitySummary {
            id: id.clone(),
            name: city.name.clone(),
            population: city.population,
            updated_at: Some(now),
            created_at: Some(now),
        };
        if let Some(t) = token {
            m.tokens.insert(t.to_owned(), id.clone());
        }
        m.names.insert(city.name, id.clone());
        m.cities.insert(id, created.clone());
        Ok(created)
    }

    fn list(&self, after: Option<&str>, limit: usize, names: &[String]) -> Vec<CitySummary> {
        let m = self.state.lock().unwrap();
        m.cities
            .values()
            .filter(|c| after.is_none_or(|a| c.id.as_str() > a))
            .filter(|c| names.is_empty() || names.contains(&c.name))
            .take(limit)
            .cloned()
            .collect()
    }

    fn put_photo(&self, id: &str, photo: StoredPhoto) {
        self.state.lock().unwrap().photos.insert(id.to_owned(), photo);
    }

    fn photo(&self, id: &str) -> Option<StoredPhoto> {
        self.state.lock().unwrap().photos.get(id).cloned()
    }
}

fn large_forecast_doc() -> Value {
    let mut entries = Vec::with_capacity(FORECAST_ENTRIES);
    for i in 0..FORECAST_ENTRIES {
        entries.push(json!({
            "hour": i,
            "humidity": 50 + (i % 40),
            "summary": format!("clear sky over coastal station {:03}", i),
            "tempC": 18.5,
            "windKph": 12.4,
        }));
    }
    json!({
        "entries": entries,
        "station": LARGE_CITY_ID,
    })
}

#[derive(Default)]
struct BenchFailTimes {
    seen: Mutex<BTreeMap<String, u32>>,
}

impl OperationAwareMiddleware for BenchFailTimes {
    fn before<'a>(
        &'a self,
        job: &'a mut OperationJob<'_>,
    ) -> Hook<'a, crucible_server_runtime_rust::Result<()>> {
        let header = |name: &str| {
            job.request()
                .headers
                .get(name)
                .and_then(|v| v.to_str().ok())
                .map(str::to_owned)
        };
        let (Some(times), Some(key)) = (header("x-fail-times"), header("x-fail-key")) else {
            return Hook::Ready(Ok(()));
        };
        let Ok(limit) = times.parse::<u32>() else {
            return Hook::Ready(Err(Rejection::malformed(
                "x-fail-times",
                "must be a whole number",
            )
            .into()));
        };
        let mut seen = self.seen.lock().unwrap();
        let count = seen.entry(key).or_default();
        if *count < limit {
            *count += 1;
            return Hook::Ready(Err(ThrottlingError {
                message: "slow down".to_owned(),
                retry_after: Some(0),
            }
            .into()));
        }
        Hook::Ready(Ok(()))
    }
}

struct BenchWeather {
    store: Arc<SeededStore>,
}

impl CreateCityOperation for BenchWeather {
    async fn create_city(
        &self,
        input: CreateCityInput,
    ) -> crucible_server_runtime_rust::Result<CreateCityOutput> {
        let city = NewCity {
            name: input.name,
            population: input.expected_revision.unwrap_or(0),
        };
        let made = self
            .store
            .create(city, input.client_token.as_deref())?;
        Ok(CreateCityOutput { city: made })
    }
}

impl GetCityOperation for BenchWeather {
    async fn get_city(
        &self,
        input: GetCityInput,
    ) -> crucible_server_runtime_rust::Result<GetCityOutput> {
        let Some(city) = self.store.get(&input.city_id) else {
            return Err(NotFoundError {
                message: "no such city".to_owned(),
                resource_id: Some(input.city_id),
            }
            .into());
        };
        let forecast = if let Some(at) = input.at {
            Some(BTreeMap::from([(
                Sky::Clear,
                json!({ "at": at.to_rfc3339() }),
            )]))
        } else {
            self.store.forecast(&input.city_id)
        };
        Ok(GetCityOutput {
            city,
            forecast,
            request_id: Some(if self.context().request_id().is_empty() {
                "no context".to_owned()
            } else {
                "req-from-server".to_owned()
            }),
        })
    }
}

impl GetCityPhotoOperation for BenchWeather {
    async fn get_city_photo(
        &self,
        input: GetCityPhotoInput,
    ) -> crucible_server_runtime_rust::Result<GetCityPhotoOutput> {
        if self.store.get(&input.city_id).is_none() {
            return Err(NotFoundError {
                message: "no such city".to_owned(),
                resource_id: Some(input.city_id),
            }
            .into());
        }
        let stored = self.store.photo(&input.city_id);
        Ok(GetCityPhotoOutput {
            caption: stored.as_ref().and_then(|s| s.caption.clone()),
            photo: stored.map(|s| s.photo),
        })
    }
}

impl ListCitiesOperation for BenchWeather {
    async fn list_cities(
        &self,
        input: ListCitiesInput,
    ) -> crucible_server_runtime_rust::Result<ListCitiesOutput> {
        let size = input.max_results.unwrap_or(100) as usize;
        let names = input.tags.unwrap_or_default();
        let mut cities = self.store.list(input.next_token.as_deref(), size + 1, &names);
        let next_token = (cities.len() > size).then(|| {
            cities.truncate(size);
            cities.last().unwrap().id.clone()
        });
        Ok(ListCitiesOutput { cities, next_token })
    }
}

impl PingOperation for BenchWeather {
    async fn ping(&self) -> crucible_server_runtime_rust::Result<()> {
        Ok(())
    }
}

impl PutCityPhotoOperation for BenchWeather {
    async fn put_city_photo(
        &self,
        input: PutCityPhotoInput,
    ) -> crucible_server_runtime_rust::Result<PutCityPhotoOutput> {
        if self.store.get(&input.city_id).is_none() {
            return Err(NotFoundError {
                message: "no such city".to_owned(),
                resource_id: Some(input.city_id),
            }
            .into());
        }
        let bytes = input.photo.clone().into_bytes();
        let photo = PhotoSummary {
            size: i32::try_from(bytes.len()).unwrap_or(i32::MAX),
            thumbnail: bytes.slice(..bytes.len().min(THUMBNAIL)).into(),
            caption: input.caption.clone(),
        };
        self.store.put_photo(
            &input.city_id,
            StoredPhoto {
                photo: input.photo,
                caption: input.caption,
            },
        );
        Ok(PutCityPhotoOutput { photo })
    }
}

impl StatusOperation for BenchWeather {
    async fn status(
        &self,
        _input: StatusInput,
    ) -> crucible_server_runtime_rust::Result<StatusOutput> {
        Ok(StatusOutput {})
    }
}

struct BenchWatcher;

impl stream_model::streams::WatchOperation for BenchWatcher {
    async fn watch(
        &self,
        input: stream_model::streams::WatchInput,
    ) -> crucible_server_runtime_rust::Result<EventStream<stream_model::streams::Event>> {
        let count: i32 = input.choice.parse().unwrap_or(2000);
        let s = stream::iter((0..count).map(|i| {
            Ok(stream_model::streams::Event::Update(
                stream_model::streams::Detail { message: i },
            ))
        }));
        Ok(EventStream::from_try_stream(s))
    }
}

impl stream_model::streams::ProbeOperation for BenchWatcher {
    async fn probe(
        &self,
    ) -> crucible_server_runtime_rust::Result<EventStream<stream_model::streams::ProbeItem>> {
        Ok(EventStream::from_try_stream(stream::iter([Ok(
            stream_model::streams::ProbeItem {
                value: "available".to_owned(),
            },
        )])))
    }
}

impl stream_model::streams::versions::v2::Migration for BenchWatcher {
    async fn legacy(
        &self,
        _input: stream_model::streams::versions::v2::LegacyInput,
    ) -> crucible_server_runtime_rust::Result<
        EventStream<stream_model::streams::versions::v2::LegacyItem>,
    > {
        Ok(EventStream::from_try_stream(stream::iter([Ok(
            stream_model::streams::versions::v2::LegacyItem {
                value: "kept".to_owned(),
            },
        )])))
    }

    async fn downgrade_detail_message(
        &self,
        message: i32,
    ) -> crucible_server_runtime_rust::Result<String> {
        Ok(message.to_string())
    }
}

fn build_weather(with_auth: bool) -> Crucible {
    let store = Arc::new(SeededStore::new());
    let translator = ExceptionTranslator::new().translate(|taken: &NameTaken| {
        ConflictError {
            message: taken.to_string(),
        }
        .into()
    });
    let mut builder = Crucible::builder(weather::operations(Arc::new(BenchWeather { store })))
        .middleware(ServiceLog::errors_only())
        .exception_translator(translator)
        .operation_middleware(BenchFailTimes::default())
        .protocol(JsonProtocol)
        .protocol(InvokeProtocol)
        .mcp(McpConfig::new().allow_all_external())
        .explorer(crucible_server_runtime_rust::explorer::Explorer::new(
            weather::DESCRIPTION,
        ));
    if with_auth {
        let path = std::env::var("BENCH_JWKS_FILE").expect("BENCH_JWKS_FILE not set");
        let text = std::fs::read_to_string(&path).expect("read BENCH_JWKS_FILE");
        let jwks: Value = serde_json::from_str(&text).expect("parse JWKS JSON");
        let config = IssuerConfig::cognito("us-east-1", "bench-pool", vec!["bench-client".into()]);
        let jwt = JwtAuthenticator::with_jwks(config, jwks).expect("with_jwks");
        let chain = AuthenticatorChain::new(vec![Arc::new(jwt)]);
        builder = builder.operation_middleware(chain);
    }
    builder.build().expect("weather bench service builds")
}

fn build_streams() -> Crucible {
    Crucible::builder(stream_model::streams::operations(Arc::new(BenchWatcher)))
        .middleware(ServiceLog::errors_only())
        .protocol(JsonProtocol)
        .protocol(InvokeProtocol)
        .build()
        .expect("streams bench service builds")
}

fn main() {
    let mut args = std::env::args().skip(1);
    let mode = args.next().unwrap_or_else(|| "weather".to_owned());
    let address = args.next().unwrap_or_else(|| "127.0.0.1:0".to_owned());

    let workers = std::env::var("BENCH_WORKERS")
        .ok()
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or_else(|| {
            std::thread::available_parallelism()
                .map(|n| n.get())
                .unwrap_or(1)
        });

    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(workers)
        .enable_all()
        .build()
        .expect("tokio runtime");

    rt.block_on(async move {
        let service = match mode.as_str() {
            "weather" => build_weather(false),
            "weather-auth" => build_weather(true),
            "streams" => build_streams(),
            other => panic!("unknown mode {other}"),
        };
        let listener = tokio::net::TcpListener::bind(&address).await.expect("bind");
        println!("listening on {}", listener.local_addr().expect("address"));
        let _ = std::io::stdout().flush();
        host::http_on(service, listener).await.expect("serve");
    });
}
