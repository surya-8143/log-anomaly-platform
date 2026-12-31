# Changelog

## [0.3.1](https://github.com/surya-8143/log-anomaly-platform/compare/v0.3.0...v0.3.1) (2026-12-31)


### Bug Fixes

* **release:** try an image's upload again when GitHub's registry fails ([#155](https://github.com/surya-8143/log-anomaly-platform/issues/155)) ([be143b4](https://github.com/surya-8143/log-anomaly-platform/commit/be143b43a6c4f7a4bf6ee5cc8984766fa1b5841f))

## [0.3.0](https://github.com/surya-8143/log-anomaly-platform/compare/v0.2.0...v0.3.0) (2026-12-31)


### Features

* **dashboard:** a website that plays back a real outage ([#153](https://github.com/surya-8143/log-anomaly-platform/issues/153)) ([7a5a29e](https://github.com/surya-8143/log-anomaly-platform/commit/7a5a29e61a3f59a35a90d79c53a4c802abdddef8))

## [0.2.0](https://github.com/surya-8143/log-anomaly-platform/compare/v0.1.0...v0.2.0) (2026-12-30)


### Features

* a link to the dashboard for others, while the laptop runs ([#152](https://github.com/surya-8143/log-anomaly-platform/issues/152)) ([9e23848](https://github.com/surya-8143/log-anomaly-platform/commit/9e23848bdc5b75101c3d1bb210b4f363b2e1b6cf))
* a way in from the internet, by HTTPS, for the dashboard only ([#133](https://github.com/surya-8143/log-anomaly-platform/issues/133)) ([f3aec8c](https://github.com/surya-8143/log-anomaly-platform/commit/f3aec8c6609e4c8d7554036e1bda29cde63f6cbd))
* Argo CD installs the commit whose images are published ([#134](https://github.com/surya-8143/log-anomaly-platform/issues/134)) ([5382490](https://github.com/surya-8143/log-anomaly-platform/commit/538249001f9f83cef039f3408f58f9110c924a33))
* ask for a retraining on the Models page, and show what came of each one ([#144](https://github.com/surya-8143/log-anomaly-platform/issues/144)) ([840c179](https://github.com/surya-8143/log-anomaly-platform/commit/840c1796845dfacfa080d6ff02ebe760070f3b54))
* collect the logs on Kubernetes, and never give up on a line ([#123](https://github.com/surya-8143/log-anomaly-platform/issues/123)) ([80c86ae](https://github.com/surya-8143/log-anomaly-platform/commit/80c86ae81e8b900eef3379dae40982c9e0e15c13))
* **deploy:** nightly backups that the server cannot read or delete ([#137](https://github.com/surya-8143/log-anomaly-platform/issues/137)) ([5378125](https://github.com/surya-8143/log-anomaly-platform/commit/5378125cf14d41ba2ae7acc75699507a990381b1))
* **deploy:** run only images that our release signed ([#136](https://github.com/surya-8143/log-anomaly-platform/issues/136)) ([27c4fb2](https://github.com/surya-8143/log-anomaly-platform/commit/27c4fb2359ab44cac898b11848bbff3246a5fccf))
* **detector:** keep every minute, counted, for the next models ([#139](https://github.com/surya-8143/log-anomaly-platform/issues/139)) ([50e5578](https://github.com/surya-8143/log-anomaly-platform/commit/50e5578b2772be79c33bfcc71330931b26966081))
* **detector:** say when the shop has moved away from the training ([#138](https://github.com/surya-8143/log-anomaly-platform/issues/138)) ([2bb4e2b](https://github.com/surya-8143/log-anomaly-platform/commit/2bb4e2bdde5f77974ba68221ee479761044a7cb6))
* let a new model watch silently for a day before it may alert anybody ([#141](https://github.com/surya-8143/log-anomaly-platform/issues/141)) ([d032fcb](https://github.com/surya-8143/log-anomaly-platform/commit/d032fcb5685e4fe2449ce129baf56e3528ccd560))
* **ml:** retrain and decide about the models by themselves in the cluster ([#142](https://github.com/surya-8143/log-anomaly-platform/issues/142)) ([b2a4956](https://github.com/surya-8143/log-anomaly-platform/commit/b2a4956412791695d93b69ab622ea9e0ee31997f))
* **ml:** retrain the live models, and let them beat the old ones first ([#140](https://github.com/surya-8143/log-anomaly-platform/issues/140)) ([3443d07](https://github.com/surya-8143/log-anomaly-platform/commit/3443d0769388fd8924884e86d4adb5841449e52a))
* one command puts everything on Kubernetes, on this machine ([#126](https://github.com/surya-8143/log-anomaly-platform/issues/126)) ([24adbe2](https://github.com/surya-8143/log-anomaly-platform/commit/24adbe2ccf15e44fb9011793d8b8b91e4a5acb72))
* Prometheus and Grafana, which watch the platform itself ([#125](https://github.com/surya-8143/log-anomaly-platform/issues/125)) ([3a06cca](https://github.com/surya-8143/log-anomaly-platform/commit/3a06cca92c5be43a3f294b121ffbb52566b57829))
* run the databases, Redpanda and MLflow on Kubernetes ([#121](https://github.com/surya-8143/log-anomaly-platform/issues/121)) ([f0a8dae](https://github.com/surya-8143/log-anomaly-platform/commit/f0a8dae97a592f507e4a89f8553f6eb043b1dfb9))
* the chaos controller on Kubernetes, where a crash is a deleted pod ([#124](https://github.com/surya-8143/log-anomaly-platform/issues/124)) ([848c7aa](https://github.com/surya-8143/log-anomaly-platform/commit/848c7aa656aa8d0440cfab319b2de3b0953e6dfc))
* the free machine at Oracle, described with Terraform ([#130](https://github.com/surya-8143/log-anomaly-platform/issues/130)) ([c873c72](https://github.com/surya-8143/log-anomaly-platform/commit/c873c72b80b059461d3ed3059ed9ade9c91e57b9))
* the server's passwords, encrypted in the repository ([#135](https://github.com/surya-8143/log-anomaly-platform/issues/135)) ([c69d3b0](https://github.com/surya-8143/log-anomaly-platform/commit/c69d3b03fa92833b5ef060fbf4f8b329d3cc5765))


### Bug Fixes

* **detector,correlator:** ask again for the place to read on ([#146](https://github.com/surya-8143/log-anomaly-platform/issues/146)) ([8fcbba9](https://github.com/surya-8143/log-anomaly-platform/commit/8fcbba934c0c28eb0d0812ba8dc39d2172ac6ae9))
* **ml:** the window model no longer minds a fraction of a millisecond ([#128](https://github.com/surya-8143/log-anomaly-platform/issues/128)) ([f8dd537](https://github.com/surya-8143/log-anomaly-platform/commit/f8dd537ca52c3ae90b67f924057254d0b7bea6b6))

## 0.1.0 (2026-12-24)


### Features

* add Redpanda, its topics and Console in the pipeline profile ([#30](https://github.com/surya-8143/log-anomaly-platform/issues/30)) ([9972881](https://github.com/surya-8143/log-anomaly-platform/commit/99728818c0afd5a2898dafbd48b06a830a25445d))
* **api:** move every route but the probes under /api ([#84](https://github.com/surya-8143/log-anomaly-platform/issues/84)) ([8109cc3](https://github.com/surya-8143/log-anomaly-platform/commit/8109cc30ca1904e3895b47c44511264477309df5))
* **chaos-controller:** campaign mode (task 5.1, part 2) ([#39](https://github.com/surya-8143/log-anomaly-platform/issues/39)) ([b6bdc6d](https://github.com/surya-8143/log-anomaly-platform/commit/b6bdc6d58bd4d6d080a521b4e7459fb6c46bdcaa))
* **chaos-controller:** named faults with their ground truth (task 5.1, part 1) ([#38](https://github.com/surya-8143/log-anomaly-platform/issues/38)) ([e1fca3f](https://github.com/surya-8143/log-anomaly-platform/commit/e1fca3f9e9852d7072b4df752b431c790dd560bd))
* **contracts:** logs.parsed JSON Schema with generated Pydantic and TypeScript types (task 4.4) ([#35](https://github.com/surya-8143/log-anomaly-platform/issues/35)) ([ac8afa3](https://github.com/surya-8143/log-anomaly-platform/commit/ac8afa3d8bc56422c64dd61d9f150ca1313dbf12))
* **correlator:** group the detector's anomalies into incidents (task 5.5 b) ([#59](https://github.com/surya-8143/log-anomaly-platform/issues/59)) ([b756441](https://github.com/surya-8143/log-anomaly-platform/commit/b75644179ae5aa36fde9967f196198bc16f3d7a1))
* **correlator:** incident events on events.live, from an outbox ([#76](https://github.com/surya-8143/log-anomaly-platform/issues/76)) ([6f3b6a4](https://github.com/surya-8143/log-anomaly-platform/commit/6f3b6a480c3c1c85e3ad526f5e99adc064238495))
* **correlator:** post incident events to a Discord webhook (task 5.5 c) ([#60](https://github.com/surya-8143/log-anomaly-platform/issues/60)) ([20db486](https://github.com/surya-8143/log-anomaly-platform/commit/20db486cce30835e6df324f15b6a33d7d95fb073))
* **dashboard:** Incidents, with each one's chaos ground truth and timeline (PLAN 7.2 c) ([#90](https://github.com/surya-8143/log-anomaly-platform/issues/90)) ([81c107a](https://github.com/surya-8143/log-anomaly-platform/commit/81c107a2e048ddcac115929971dc94a1a28284c5))
* **dashboard:** kept answers on a failed refresh, Try again, keys for Live Logs, phone tables (PLAN 7.3 b) ([#94](https://github.com/surya-8143/log-anomaly-platform/issues/94)) ([d00910b](https://github.com/surya-8143/log-anomaly-platform/commit/d00910bc9384f52b8a5444ee77c440a704ff0909))
* **dashboard:** Live Logs and a trace's lines (PLAN 7.2 b) ([#89](https://github.com/surya-8143/log-anomaly-platform/issues/89)) ([22472cc](https://github.com/surya-8143/log-anomaly-platform/commit/22472ccc85cda87d5036f2990670f915e357335e))
* **dashboard:** Overview with hand-drawn SVG charts (PLAN 7.2 a) ([#86](https://github.com/surya-8143/log-anomaly-platform/issues/86)) ([b9adf8b](https://github.com/surya-8143/log-anomaly-platform/commit/b9adf8b13e2e2d08cab92dec83f06dab230fb433))
* **dashboard:** scaffold the React app with a client typed from openapi.json ([#85](https://github.com/surya-8143/log-anomaly-platform/issues/85)) ([67081ac](https://github.com/surya-8143/log-anomaly-platform/commit/67081acbd40f16bbad2ade23208f3cdfe25daf95))
* **dashboard:** Templates and Models, with drift charts (PLAN 7.2 d) ([#91](https://github.com/surya-8143/log-anomaly-platform/issues/91)) ([029da00](https://github.com/surya-8143/log-anomaly-platform/commit/029da00b18f68b1cc6791e540d3eced1ae926652))
* **dashboard:** theme switch, narrow screens, skip link, tab titles and a page error (PLAN 7.3 a) ([#93](https://github.com/surya-8143/log-anomaly-platform/issues/93)) ([8b7cfb2](https://github.com/surya-8143/log-anomaly-platform/commit/8b7cfb2f06d96ea50ebd0f9377a62a6dd2c2419d))
* **detector:** load MLflow's champion models and hot-reload them (task 5.4 c) ([#54](https://github.com/surya-8143/log-anomaly-platform/issues/54)) ([97dc8cd](https://github.com/surya-8143/log-anomaly-platform/commit/97dc8cd218aef05a548b79c8773b85d20e64ad45))
* **detector:** progress markers on the anomalies topic (task 5.5 a) ([#58](https://github.com/surya-8143/log-anomaly-platform/issues/58)) ([b66f097](https://github.com/surya-8143/log-anomaly-platform/commit/b66f09741945fdd1736578fa88525743ef5b5675))
* **detector:** record which model version judged, and from when ([#66](https://github.com/surya-8143/log-anomaly-platform/issues/66)) ([4b5c801](https://github.com/surya-8143/log-anomaly-platform/commit/4b5c801741f646b087445ab2dfc86eaa60aed8e0))
* **detector:** the anomalies contract and the detector's tables ([#52](https://github.com/surya-8143/log-anomaly-platform/issues/52)) ([46f5cbf](https://github.com/surya-8143/log-anomaly-platform/commit/46f5cbf188817bb1ed29472afa20c129e163cdf2))
* **detector:** the detector's core, with parity tests against logad ([#50](https://github.com/surya-8143/log-anomaly-platform/issues/50)) ([0563a41](https://github.com/surya-8143/log-anomaly-platform/commit/0563a41141a103ab58b72b48b820d0e777e2e416))
* **detector:** the service that reads logs.parsed and sends anomalies ([#53](https://github.com/surya-8143/log-anomaly-platform/issues/53)) ([956c4f5](https://github.com/surya-8143/log-anomaly-platform/commit/956c4f51bc25228c69e08715e6c051929a9f75c4))
* Helm charts for the platform's own services ([#119](https://github.com/surya-8143/log-anomaly-platform/issues/119)) ([dbf1a53](https://github.com/surya-8143/log-anomaly-platform/commit/dbf1a53aaa5bd22fc38094ad6986f53cc19c4588))
* Helm charts for the shop, from one shared template ([#118](https://github.com/surya-8143/log-anomaly-platform/issues/118)) ([a0457ef](https://github.com/surya-8143/log-anomaly-platform/commit/a0457ef858cea392e08d463e4fb52f32b162be1f))
* **loadtest:** k6 shoppers on a day's traffic curve ([#26](https://github.com/surya-8143/log-anomaly-platform/issues/26)) ([a57ba26](https://github.com/surya-8143/log-anomaly-platform/commit/a57ba26a060d4dbb7c12d1b4e5ddb6af736e7f47))
* **log-ingestor:** drop days older than the retention, hourly (task 4.5) ([#36](https://github.com/surya-8143/log-anomaly-platform/issues/36)) ([28deeed](https://github.com/surya-8143/log-anomaly-platform/commit/28deeedb881a93001e8943b3909c86ac4b79af11))
* **log-ingestor:** full-text index on log_events.message for log search ([#71](https://github.com/surya-8143/log-anomaly-platform/issues/71)) ([c0c2022](https://github.com/surya-8143/log-anomaly-platform/commit/c0c20221f328f90520cc108258a4a8a3e38bfa90))
* **log-ingestor:** template shop logs into platform-db and logs.parsed (task 4.3) ([#34](https://github.com/surya-8143/log-anomaly-platform/issues/34)) ([9335a60](https://github.com/surya-8143/log-anomaly-platform/commit/9335a6032eacf3417fa55e6a48af71dd0330c871))
* **ml:** baseline anomaly models and training loop ([#5](https://github.com/surya-8143/log-anomaly-platform/issues/5)) ([b5b8563](https://github.com/surya-8143/log-anomaly-platform/commit/b5b85634bd2c3ac9d75305a7d1c21d1732cdf69f))
* **ml:** DeepLog next-template LSTM in the HDFS pipeline (task 2.1) ([#11](https://github.com/surya-8143/log-anomaly-platform/issues/11)) ([ef172af](https://github.com/surya-8143/log-anomaly-platform/commit/ef172afe95811156f5ce1fb014abde0d31a30f5a))
* **ml:** evaluate a chaos campaign against the incidents it caused (task 5.6 a) ([#61](https://github.com/surya-8143/log-anomaly-platform/issues/61)) ([637b5a8](https://github.com/surya-8143/log-anomaly-platform/commit/637b5a88312d37fab9d09f5efeea5dade47d9cfe))
* **ml:** evaluation with validation thresholds and a generated benchmark ([#6](https://github.com/surya-8143/log-anomaly-platform/issues/6)) ([2f397b0](https://github.com/surya-8143/log-anomaly-platform/commit/2f397b03a84acc6f0becef7220ff89cf210791ad))
* **ml:** event-count features with a train-only vocabulary (Phase 1, task 1.4) ([#4](https://github.com/surya-8143/log-anomaly-platform/issues/4)) ([c951d2a](https://github.com/surya-8143/log-anomaly-platform/commit/c951d2aada8efc40fcb3ad00aa853f7966f7fc8f))
* **ml:** HDFS EDA notebook with tested analysis helpers ([#10](https://github.com/surya-8143/log-anomaly-platform/issues/10)) ([7fe43d6](https://github.com/surya-8143/log-anomaly-platform/commit/7fe43d630195eb62166d73f8c91ae51a09e801c6))
* **ml:** HDFS_v1 download, Drain3 parsing and block sessions (Phase 1, tasks 1.1-1.3) ([#3](https://github.com/surya-8143/log-anomaly-platform/issues/3)) ([a3b0f5a](https://github.com/surya-8143/log-anomaly-platform/commit/a3b0f5a5a6fb0d46be80335e07772045c3c79d5d))
* **ml:** import the Kaggle LogBERT zip, checked, into MLflow (task 2.5) ([#15](https://github.com/surya-8143/log-anomaly-platform/issues/15)) ([b7a292f](https://github.com/surya-8143/log-anomaly-platform/commit/b7a292f02e13beefb5962f93b796456b27b46818))
* **ml:** logad export builds the shop's dataset from platform-db (task 5.2) ([#40](https://github.com/surya-8143/log-anomaly-platform/issues/40)) ([a02391a](https://github.com/surya-8143/log-anomaly-platform/commit/a02391a04e0411476a73cfe376e6bab57ccb0140))
* **ml:** LogBERT-lite and the Kaggle GPU notebook (task 2.4) ([#14](https://github.com/surya-8143/log-anomaly-platform/issues/14)) ([13bada7](https://github.com/surya-8143/log-anomaly-platform/commit/13bada7b6b9a6516c1fa3c6bb16775f5942542b5))
* **ml:** LogBERT-lite joins the benchmark and the registry (task 2.7) ([#20](https://github.com/surya-8143/log-anomaly-platform/issues/20)) ([27ed459](https://github.com/surya-8143/log-anomaly-platform/commit/27ed4592f0a98d8cedee8bc3d2a9102ee2ec1e73))
* **ml:** MLflow model registry with champion/challenger aliases and a model card (task 2.3) ([#13](https://github.com/surya-8143/log-anomaly-platform/issues/13)) ([905f4f6](https://github.com/surya-8143/log-anomaly-platform/commit/905f4f6643bfb64fa81d9a36ca7a730794d55aaf))
* **ml:** ONNX export with a parity gate, ONNX Runtime scoring and latency benchmark (task 2.2) ([#12](https://github.com/surya-8143/log-anomaly-platform/issues/12)) ([61bfba7](https://github.com/surya-8143/log-anomaly-platform/commit/61bfba7d85195e18891cb4787470245d34aa944d))
* **ml:** pandera data contracts and Hypothesis property tests ([#9](https://github.com/surya-8143/log-anomaly-platform/issues/9)) ([23b4a82](https://github.com/surya-8143/log-anomaly-platform/commit/23b4a82a2431395ae4d3de22d7019a679cf894c7))
* **ml:** registry accepts imported ONNX models, each with its own check (task 2.7, part 1) ([#17](https://github.com/surya-8143/log-anomaly-platform/issues/17)) ([e403e95](https://github.com/surya-8143/log-anomaly-platform/commit/e403e95b7bd945793a85c850713a8854444df32a))
* **ml:** reproducible DVC pipeline and MLflow experiment tracking ([#7](https://github.com/surya-8143/log-anomaly-platform/issues/7)) ([2d9f2c4](https://github.com/surya-8143/log-anomaly-platform/commit/2d9f2c43ac8cd5368080befc2287c59420d99416))
* **ml:** the shop's trace model, known patterns compared with LogBERT-lite (task 5.3) ([#49](https://github.com/surya-8143/log-anomaly-platform/issues/49)) ([fc46c3d](https://github.com/surya-8143/log-anomaly-platform/commit/fc46c3dd0cf37ff62242643f21cf6041d45f33cc))
* **ml:** the shop's window model, PCA residual per service (task 5.3, part 1) ([#46](https://github.com/surya-8143/log-anomaly-platform/issues/46)) ([326382a](https://github.com/surya-8143/log-anomaly-platform/commit/326382aea4aa3b03b1b2718120c61bf1584b2ef6))
* **ml:** training time, model size and latency in the benchmark (task 2.6) ([#16](https://github.com/surya-8143/log-anomaly-platform/issues/16)) ([8507028](https://github.com/surya-8143/log-anomaly-platform/commit/850702884e4cac26f014b32ed1ac5f4bc7eda6d7))
* **platform-api:** /readyz and metrics on a port of their own ([#80](https://github.com/surya-8143/log-anomaly-platform/issues/80)) ([db324c1](https://github.com/surya-8143/log-anomaly-platform/commit/db324c135b8a53e18cd4c5731d28780f5d64319a))
* **platform-api:** accounts with argon2id passwords, an admin from .env, a demo with none ([#68](https://github.com/surya-8143/log-anomaly-platform/issues/68)) ([5dc6b14](https://github.com/surya-8143/log-anomaly-platform/commit/5dc6b1458e56427145796c9912b61ec57597bad4))
* **platform-api:** chaos through chaos-controller, with the demo's limit ([#75](https://github.com/surya-8143/log-anomaly-platform/issues/75)) ([30a1087](https://github.com/surya-8143/log-anomaly-platform/commit/30a1087c3689dab1f725e466c0522fe80b57862d))
* **platform-api:** errors as RFC 9457 problem details ([#78](https://github.com/surya-8143/log-anomaly-platform/issues/78)) ([6f4719e](https://github.com/surya-8143/log-anomaly-platform/commit/6f4719ee5c9dc4b55abfe955e4bc1fe910ede9cf))
* **platform-api:** live feed over the WebSocket /ws/live ([#77](https://github.com/surya-8143/log-anomaly-platform/issues/77)) ([cd5e155](https://github.com/surya-8143/log-anomaly-platform/commit/cd5e15539b4c4e9f88c243f0698082aee8f00a80))
* **platform-api:** log search, GET /logs ([#73](https://github.com/surya-8143/log-anomaly-platform/issues/73)) ([76bd913](https://github.com/surya-8143/log-anomaly-platform/commit/76bd913a76359fa90fbe3eef3b55014260dba036))
* **platform-api:** own api schema and a read-only role in platform-db ([#67](https://github.com/surya-8143/log-anomaly-platform/issues/67)) ([e8af200](https://github.com/surya-8143/log-anomaly-platform/commit/e8af2002ae47616f93bf4aae11b8417f8e283b71))
* **platform-api:** rate limits and CORS by allow-list ([#79](https://github.com/surya-8143/log-anomaly-platform/issues/79)) ([0d126e1](https://github.com/surya-8143/log-anomaly-platform/commit/0d126e1ba362cd5ce55586204637f5034646ef69))
* **platform-api:** sign-in over HTTP with rotating refresh tokens ([#69](https://github.com/surya-8143/log-anomaly-platform/issues/69)) ([2956308](https://github.com/surya-8143/log-anomaly-platform/commit/29563081e3cfc2864a0f2ef8d13f6d18b7e182ea))
* **platform-api:** the API's image and Compose service ([#70](https://github.com/surya-8143/log-anomaly-platform/issues/70)) ([07ea691](https://github.com/surya-8143/log-anomaly-platform/commit/07ea691f698976e3421085c35debf863f41f421e))
* **platform-api:** the dashboard's reads, with keyset pages ([#72](https://github.com/surya-8143/log-anomaly-platform/issues/72)) ([d8e7028](https://github.com/surya-8143/log-anomaly-platform/commit/d8e70284b6ea73dec67a4fc97c582519875f5f54))
* **platform-api:** the models, from MLflow's registry ([#74](https://github.com/surya-8143/log-anomaly-platform/issues/74)) ([e41e64c](https://github.com/surya-8143/log-anomaly-platform/commit/e41e64c7a78d259cc08d618f11b12fc473f1f403))
* **platform-api:** the OpenAPI document kept in contracts/openapi.json ([#81](https://github.com/surya-8143/log-anomaly-platform/issues/81)) ([6a4b8b9](https://github.com/surya-8143/log-anomaly-platform/commit/6a4b8b99dba2ba46fb2885c7f91f66c0ec484e73))
* progress markers in logs.parsed ([#55](https://github.com/surya-8143/log-anomaly-platform/issues/55)) ([35e5eeb](https://github.com/surya-8143/log-anomaly-platform/commit/35e5eeb6a438a8aea24293b0dc785ad206b1034f))
* run our containers read-only and without root's rights ([#117](https://github.com/surya-8143/log-anomaly-platform/issues/117)) ([8e1a69d](https://github.com/surya-8143/log-anomaly-platform/commit/8e1a69db0bf3a5ad880c24d3df68c09ed6785c32))
* ship the shop's Docker logs to logs.raw with the OpenTelemetry Collector ([#31](https://github.com/surya-8143/log-anomaly-platform/issues/31)) ([d6bbe18](https://github.com/surya-8143/log-anomaly-platform/commit/d6bbe189a55745ad9692b5c280447d56dca6b428))
* **shop-payments:** simulated authorize and capture in Go ([#23](https://github.com/surya-8143/log-anomaly-platform/issues/23)) ([bb75c16](https://github.com/surya-8143/log-anomaly-platform/commit/bb75c161f61db3811d61b440ea4b35c1686116bf))
* **shop:** add shop-orders with Postgres behind Toxiproxy ([#22](https://github.com/surya-8143/log-anomaly-platform/issues/22)) ([8ca053a](https://github.com/surya-8143/log-anomaly-platform/commit/8ca053a095a06f529b8588a902e3f5da81be9d18))
* **shop:** add shop-storefront with the shared JSON log format ([#21](https://github.com/surya-8143/log-anomaly-platform/issues/21)) ([5d59093](https://github.com/surya-8143/log-anomaly-platform/commit/5d590935b9b9540a41cc9c3befbe3f0b1b002158))
* **shop:** fault hooks in all three services ([#25](https://github.com/surya-8143/log-anomaly-platform/issues/25)) ([cd378e6](https://github.com/surya-8143/log-anomaly-platform/commit/cd378e65df6b6e4fbf5a36c729a2c197ef71b132))
* **shop:** the whole shop in Compose ([#27](https://github.com/surya-8143/log-anomaly-platform/issues/27)) ([8d34a6e](https://github.com/surya-8143/log-anomaly-platform/commit/8d34a6e7399948bd55364b2d2c06e208c8716fc9))
* **shop:** trace context and RED metrics in all three services ([#24](https://github.com/surya-8143/log-anomaly-platform/issues/24)) ([7b6ba8e](https://github.com/surya-8143/log-anomaly-platform/commit/7b6ba8ed934b40bb774cd6faec8dfc27c7467872))
* the Chaos Lab, with a time-to-detect stopwatch (PLAN 7.2 e) ([#92](https://github.com/surya-8143/log-anomaly-platform/issues/92)) ([3065dce](https://github.com/surya-8143/log-anomaly-platform/commit/3065dce1494a83d1a1aa282de9c6e31537bfbcbd))


### Bug Fixes

* count log lines per minute so the API's slow reads stop counting every line ([#101](https://github.com/surya-8143/log-anomaly-platform/issues/101)) ([0bab36e](https://github.com/surya-8143/log-anomaly-platform/commit/0bab36e695399a1da15e99f8989149d0eef675c8))
* **detector:** find finished traces in queues, not by a scan per line ([#99](https://github.com/surya-8143/log-anomaly-platform/issues/99)) ([a3ab249](https://github.com/surya-8143/log-anomaly-platform/commit/a3ab24906252931b1407f9f98314b2f11455b5ca))
* **detector:** follow log-ingestor's progress markers, not end-of-partition ([#56](https://github.com/surya-8143/log-anomaly-platform/issues/56)) ([fea72d3](https://github.com/surya-8143/log-anomaly-platform/commit/fea72d3f6b015f1cf86c52340da14a3230c0f466))
* **ml:** give a row overlapping two faults to the latest one ([#47](https://github.com/surya-8143/log-anomaly-platform/issues/47)) ([37ce785](https://github.com/surya-8143/log-anomaly-platform/commit/37ce785b10bb324b775cfed6ccaa6d102fe8da34))
* **ml:** Kaggle notebook installs logad with uv and the repo's override ([#18](https://github.com/surya-8143/log-anomaly-platform/issues/18)) ([4b0b3d7](https://github.com/surya-8143/log-anomaly-platform/commit/4b0b3d7e25bff183457a04011266bd73b79975c6))
* **ml:** Kaggle notebook trains in a new Python process ([#19](https://github.com/surya-8143/log-anomaly-platform/issues/19)) ([3256625](https://github.com/surya-8143/log-anomaly-platform/commit/3256625be8a71c669f4f21bf78bb7f7aca01f05c))
* require Node 24.16+, as Node 24.15 crashes at random on Windows ([#28](https://github.com/surya-8143/log-anomaly-platform/issues/28)) ([0b1b04b](https://github.com/surya-8143/log-anomaly-platform/commit/0b1b04bf539d0152b5ca6ff67914308519fe0ebb))
* stop ONNX Runtime from reporting its usage to Microsoft ([#114](https://github.com/surya-8143/log-anomaly-platform/issues/114)) ([49f93b9](https://github.com/surya-8143/log-anomaly-platform/commit/49f93b9e49357d8d4c907432285ca6d18aae4d9e))
