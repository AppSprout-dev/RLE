# Changelog

## [0.8.0](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.7.4...rimworld-learning-environment-v0.8.0) (2026-12-29)


### Features

* **brief:** add recoverable delta-encoded ScenarioBrief compression ([3903096](https://github.com/AppSprout-dev/RLE/commit/39030960cf78bb7b4027e7c645b8e37284c7c796))
* **cli:** wire --brief-mode and --replay-bundle into run entrypoints ([a58bdc9](https://github.com/AppSprout-dev/RLE/commit/a58bdc9097d1ab08dd9776d9052a4aecf89f81a1))
* deterministically verifiable eval engine (MCP fencing, stateful replay/ATIF, delta briefs, Surplus routing, pass^k & manifests) ([f24a865](https://github.com/AppSprout-dev/RLE/commit/f24a86588711384ae7a493f5569e2604fd34c125))
* **replay:** stateful offline simulator, keyframe+delta bundle, ATIF v2.0, and rescorer ([061fa37](https://github.com/AppSprout-dev/RLE/commit/061fa37fe9c69c48cfa7e174ab2248d0fce087f8))
* **routing:** Surplus-ready OpenAI-compat routing, 404 skip-tick, and cost provenance ([eceaa34](https://github.com/AppSprout-dev/RLE/commit/eceaa349deb102ce8faccc4e69d60bdf7a87f6d4))
* **stats:** add pass^k, paired-seed CIs, routed Pareto, spread manifest, HF guard, and challenge packs ([dec8f69](https://github.com/AppSprout-dev/RLE/commit/dec8f69936b45045fecf13797531d8a97d0ab871))


### Bug Fixes

* **auth:** never send OpenRouter fallback keys to non-OpenRouter hosts ([8db5a3d](https://github.com/AppSprout-dev/RLE/commit/8db5a3d02083d254d39c09846c2317e660c4617c))
* **harness:** keep metering when a discount 404 lands mid-turn ([1bfe405](https://github.com/AppSprout-dev/RLE/commit/1bfe405b35bd885b9e2d7099d7ef81cb132d93c9))
* **mcp:** fence per-tick write ledger, drain on timeout, and align scoring parity ([31aa00f](https://github.com/AppSprout-dev/RLE/commit/31aa00fbd1532ce8cc80847aaa42bb41b9189999))

## [0.7.4](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.7.3...rimworld-learning-environment-v0.7.4) (2026-10-21)


### Bug Fixes

* bump certifi to 2026.10.19 after eMudhra CA compromise ([2d7a1e0](https://github.com/AppSprout-dev/RLE/commit/2d7a1e02a81ea5d1fb21ff16e065a9ba7423de1b))

## [0.7.3](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.7.2...rimworld-learning-environment-v0.7.3) (2026-10-07)


### Documentation

* define public-proof challenge packs ([7f3390b](https://github.com/AppSprout-dev/RLE/commit/7f3390b2a34ef73b195bed4b4956f1bb1ce95eea))
* public-proof challenge packs and CoT refusal ([c444f4d](https://github.com/AppSprout-dev/RLE/commit/c444f4d92e2dbea0e28c77fcf94a19bda9f5b5e6))

## [0.7.2](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.7.1...rimworld-learning-environment-v0.7.2) (2026-09-08)


### Documentation

* retarget live board cite to spread-2026-09-07 ([#78](https://github.com/AppSprout-dev/RLE/issues/78)) ([304151b](https://github.com/AppSprout-dev/RLE/commit/304151bdf5e3e6ad896c50e8890d487446ba78ea))

## [0.7.1](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.7.0...rimworld-learning-environment-v0.7.1) (2026-09-08)


### Bug Fixes

* preflight gates so keeper Crashlanded failures are not model noise ([#72](https://github.com/AppSprout-dev/RLE/issues/72)) ([e7eb120](https://github.com/AppSprout-dev/RLE/commit/e7eb120ddcfeabc02a64f89a1a502cd502838b0d))
* probe compiled RIMAPI DLL before Workshop ([#70](https://github.com/AppSprout-dev/RLE/issues/70)) ([e940ef8](https://github.com/AppSprout-dev/RLE/commit/e940ef89b6de7fdec98d2d3211baec12ac93b1dd))
* research unblock adapters after [#75](https://github.com/AppSprout-dev/RLE/issues/75)/[#76](https://github.com/AppSprout-dev/RLE/issues/76) (bench def + progress merge) ([#77](https://github.com/AppSprout-dev/RLE/issues/77)) ([d0de6c6](https://github.com/AppSprout-dev/RLE/commit/d0de6c61cb515ef2515edc8b2dd049d8ed839102))
* stage pinned docker/saves into AppData before native game/load ([#76](https://github.com/AppSprout-dev/RLE/issues/76)) ([c9b5147](https://github.com/AppSprout-dev/RLE/commit/c9b51474ce16b4b9c2a449b5bca0e9d0bd8dbe22))
* unblock Crashlanded research scoring (seed bench + brief observability) ([#75](https://github.com/AppSprout-dev/RLE/issues/75)) ([fa5b43f](https://github.com/AppSprout-dev/RLE/commit/fa5b43f2ea995b687f20deaa773540e7c82e05e2))


### Documentation

* lock 25-tick as default short horizon ([#74](https://github.com/AppSprout-dev/RLE/issues/74)) ([07d6f43](https://github.com/AppSprout-dev/RLE/commit/07d6f4349c599b3a5106420af03d949773b3b21a))
* N × ticks sequence for harness QA → stats ([#73](https://github.com/AppSprout-dev/RLE/issues/73)) ([14c8ba0](https://github.com/AppSprout-dev/RLE/commit/14c8ba0fb4b8dc43f3ff80ba3c9410424099ca2e))
* opt-in W&B/Weave runbook for AppSprout Crashlanded benchmarks ([#68](https://github.com/AppSprout-dev/RLE/issues/68)) ([8bea8f6](https://github.com/AppSprout-dev/RLE/commit/8bea8f65e8f9ab862a26fa169661fb60fec589ba))

## [0.7.0](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.6.0...rimworld-learning-environment-v0.7.0) (2026-09-07)


### Features

* add raw-openrouter OpenRouter model-only baseline harness ([#67](https://github.com/AppSprout-dev/RLE/issues/67)) ([6749db3](https://github.com/AppSprout-dev/RLE/commit/6749db3dc90c569c11ee53e5c96a5c200cffd9b5))


### Bug Fixes

* install felix and mcp extras in scheduled Benchmark smoke ([#63](https://github.com/AppSprout-dev/RLE/issues/63)) ([2d52956](https://github.com/AppSprout-dev/RLE/commit/2d529562ca23ff86353f05f3550de545c998b0dd))


### Documentation

* acknowledge published scoring 1.2 Sep 6 board ([#65](https://github.com/AppSprout-dev/RLE/issues/65)) ([2b37bf3](https://github.com/AppSprout-dev/RLE/commit/2b37bf303e93e093b72a3855ce99b487ef4df74a))
* list public claude-code and cursor-agent harnesses ([#66](https://github.com/AppSprout-dev/RLE/issues/66)) ([1594787](https://github.com/AppSprout-dev/RLE/commit/1594787695900cc9cf2633cf7496dcf994d618b5))

## [0.6.0](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.5.0...rimworld-learning-environment-v0.6.0) (2026-09-07)


### Features

* provider-truth cost metering with cost_source ([#62](https://github.com/AppSprout-dev/RLE/issues/62)) ([3a8ba2b](https://github.com/AppSprout-dev/RLE/commit/3a8ba2bfe05dcfa9bcb9c514b4fa5fe905a58dc3))


### Bug Fixes

* pass raw-grok argv via RLE_GROK_ARGV_JSON on Windows .cmd/.bat ([#60](https://github.com/AppSprout-dev/RLE/issues/60)) ([9a1dc75](https://github.com/AppSprout-dev/RLE/commit/9a1dc757b1fc1d8b4f7b53269f289d031982418f))

## [0.5.0](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.4.2...rimworld-learning-environment-v0.5.0) (2026-09-06)


### Features

* container-reachable MCP host for Docker harnesses ([#58](https://github.com/AppSprout-dev/RLE/issues/58)) ([771911b](https://github.com/AppSprout-dev/RLE/commit/771911b8afa5cac59c3aa4d396d2afdbfecc460f))
* Felix roster/merge opts and raw-grok model baseline ([#59](https://github.com/AppSprout-dev/RLE/issues/59)) ([99e4784](https://github.com/AppSprout-dev/RLE/commit/99e478447d7df277c42ce6c1c218bbd192a100d3))


### Documentation

* add ELI5 blurb at top of README ([#56](https://github.com/AppSprout-dev/RLE/issues/56)) ([3220bf8](https://github.com/AppSprout-dev/RLE/commit/3220bf84d8befc7a252caf383daec88df8d90645))

## [0.4.2](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.4.1...rimworld-learning-environment-v0.4.2) (2026-09-04)


### Documentation

* **CLAUDE:** CentralPost/SSE/helix sections scoped to the Felix harness ([80592f9](https://github.com/AppSprout-dev/RLE/commit/80592f987565220f5628fb03bace59ea9da86a15))
* README, CONTRIBUTING and CLAUDE.md reflect the harness x model benchmark ([fd82549](https://github.com/AppSprout-dev/RLE/commit/fd825498b4d2b6a61477058b526e8a781ad84ed2))
* README/CONTRIBUTING/CLAUDE reflect the harness x model benchmark ([c1d9ea6](https://github.com/AppSprout-dev/RLE/commit/c1d9ea6b878e388ba1eb8b74a02bb06e5a790dfa))

## [0.4.1](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.4.0...rimworld-learning-environment-v0.4.1) (2026-08-31)


### Documentation

* replace stale 6-model README benchmark table with public 11-model spread ([#48](https://github.com/AppSprout-dev/RLE/issues/48)) ([d656db3](https://github.com/AppSprout-dev/RLE/commit/d656db32876f17b4b3f245d5ceb0fc17e5d71ae2))

## [0.4.0](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.3.0...rimworld-learning-environment-v0.4.0) (2026-06-12)


### Features

* add export_site_data.py website fold-in exporter ([aa71f15](https://github.com/AppSprout-dev/RLE/commit/aa71f15da62fd9ea998026b4ee81cb2dc77d9665))
* add export_site_data.py website fold-in exporter ([2c27cc4](https://github.com/AppSprout-dev/RLE/commit/2c27cc43d99f7846845683a2b4d8718707631400))
* HuggingFace dataset integration ([8a20c18](https://github.com/AppSprout-dev/RLE/commit/8a20c18aa79de2d8d6b6c7e3707506b8c407ec81))
* HuggingFace dataset integration (closes [#45](https://github.com/AppSprout-dev/RLE/issues/45)) ([82911be](https://github.com/AppSprout-dev/RLE/commit/82911be6858f4f548cc2ae871f66ac22e5958a99))
* spread capture polish — model-labeled ticker, dashboard tick mirror ([53995be](https://github.com/AppSprout-dev/RLE/commit/53995be9076bec28bc6a1003679f592a4ad4b6df))
* spread capture polish + post-spread harness fixes ([6a84657](https://github.com/AppSprout-dev/RLE/commit/6a846574285604afc91bcca48c40ee1ce43514c7))


### Bug Fixes

* billed-cost reconciliation + no-pause speed keepalive ([209b275](https://github.com/AppSprout-dev/RLE/commit/209b275948d131330c5629a5abbecaafc89dcadf))
* billed-cost reconciliation + no-pause speed keepalive ([ce97a6c](https://github.com/AppSprout-dev/RLE/commit/ce97a6c2cd86b5025f340db8132f103adc57d52a))
* stockpile overlap guard, semantic priority parsing, window preflight ([6b33521](https://github.com/AppSprout-dev/RLE/commit/6b33521a79c47ab7c98a62703ba8a7646191fb82))

## [0.3.0](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.2.0...rimworld-learning-environment-v0.3.0) (2026-06-11)


### Features

* OBS production studio automation for benchmark capture ([6af463d](https://github.com/AppSprout-dev/RLE/commit/6af463deb4ae5d025fd3c81a7ae28517890a5f4e))
* OBS production studio automation for benchmark capture ([8bc321d](https://github.com/AppSprout-dev/RLE/commit/8bc321d265b4380a6a9a7b9791bfcbfb9b63ca14))

## [0.2.0](https://github.com/AppSprout-dev/RLE/compare/rimworld-learning-environment-v0.1.0...rimworld-learning-environment-v0.2.0) (2026-06-11)


### Features

* reasoning-token costs, growing-zone overlap guard, auto-dismiss dialogs, camera director ([#33](https://github.com/AppSprout-dev/RLE/issues/33), [#34](https://github.com/AppSprout-dev/RLE/issues/34)) ([c48b408](https://github.com/AppSprout-dev/RLE/commit/c48b408ffff5d89a17f14a9130c100dbc600aa1c))
* reasoning-token costs, growing-zone overlap guard, auto-dismiss dialogs, camera director ([#33](https://github.com/AppSprout-dev/RLE/issues/33), [#34](https://github.com/AppSprout-dev/RLE/issues/34)) ([563f976](https://github.com/AppSprout-dev/RLE/commit/563f97698a78f84a52d1c1fe977300164676ab76))

## 0.1.0 (2026-06-11)

First tagged release. RLE is a multi-agent benchmark where 7 Felix Agent SDK
role-specialized LLM agents manage a RimWorld colony — multi-agent coordination
under uncertainty.

### Features

* **7-agent architecture** — MapAnalyst (spatial, runs first) + ResourceManager,
  DefenseCommander, ResearchDirector, SocialOverseer, ConstructionPlanner,
  MedicalOfficer, coordinating through Felix CentralPost hub-spoke.
* **Deterministic spatial analysis** — MAP_SUMMARY with verified build/farm/stockpile
  coordinates injected into every agent; agents may not invent coordinates.
* **6 scenarios** — Crashlanded, First Winter, Toxic Fallout, Raid Defense,
  Plague Response, Ship Launch, each with victory/failure conditions and weight overrides.
* **10-metric weighted composite scoring** with bootstrap confidence intervals and
  per-tick CSV export.
* **Provider-agnostic** via felix-agent-sdk 0.3.0 native async — local (LM Studio),
  OpenRouter, Anthropic, OpenAI, and the claude-code subscription provider.
* **RIMAPI integration** — async REST client + SSE event stream (raids, deaths,
  mental breaks injected into agent context).
* **Pinned no-agent baseline** — N=4, colony dead by day 8, committed as a provenance
  sidecar; every agent run is measured against it.
* **Helix phase adaptation** — exploration → analysis → synthesis as the colony progresses.
* **Docker headless mode**, React dashboard with 5 RLE widgets, W&B/HuggingFace loggers.
* **Post-run analysis & media toolkit** — cross-model leaderboard, story mining, footage
  indexing, and the `/run-analysis` skill.

### Notes

* First public benchmark data: a 6-model spread (Crashlanded, N=1 content-first).
  Grok 4.3 led on mean composite; full caveats in the README.
* 458 tests, mypy strict, ruff clean.
