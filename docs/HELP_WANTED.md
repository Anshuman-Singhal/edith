# Help wanted

None of these tasks touches a 🔒 locked lane in [STATUS.md](STATUS.md). Most of them can't be done by code: they need hands, ears, hardware or judgment. Each task says where its output goes. Anything not code goes under `contrib/<topic>/`, which anyone may write to.

**To claim a task:** open a draft PR titled `claim: <task id>` that adds your name to the task's row below. When it merges, the task is yours. This stops two people doing the same task.

| ID | Task | Why it matters | Output → where | Done when | Reviewer | Claimed by |
|---|---|---|---|---|---|---|
| H1 | **Record real voices.** 5+ people read the command script (`contrib/voice/script.md`, generated from the grammar fixtures) on a phone, in a quiet room and near a fan or road | Goal 1 needs real speech; we only have TTS today. Get a short written consent from each speaker | WAVs to the team Drive folder (never git). `contrib/voice/manifest.csv` lists file, speaker id, device, room, dB(A) if known | ≥5 speakers × full script, manifest committed | Om | |
| H2 | **Find noise recordings.** Wind, rotor/drone, vehicle idle, crowd, rain, gunfire-free range ambience | Noise robustness tests at 60–95 dB(A) | `contrib/noise/candidates.md`: URL, license (CC0/CC-BY only), duration, sha256 | ≥6 sources, all permissive | Om | |
| H3 | **Check ATAK on the LAN.** Install ATAK-CIV on an Android phone on the same Wi-Fi as a laptop; confirm it shows a CoT point sent by multicast (239.2.3.1:6969). After D5 lands: check `t-x-d-d` delete and that a re-sent point moves | Open hardware question in interfaces §7 | `contrib/atak/notes.md`: phone, ATAK version, screenshots in Drive, what worked | Point shows up; delete behaviour recorded | Simon | |
| H4 | **Dig up RayNeo X3 Pro facts.** Forums, Reddit, the Feishu docs, YouTube teardowns: developer-mode gesture, adb over Wi-Fi, display mode (side-by-side?), temple touch events, Android version, battery under camera load | Every UNVERIFIED in `docs/bringup/TESTS.md` we can answer before the glasses arrive saves session time | `contrib/research/rayneo.md`, one claim per line with a link | 10+ sourced claims | Arjun | |
| H5 | **Find cost-model sources.** Real prices with links: rugged Android phones, the X3 Pro, Skydio/Teal/Parrot drones, comparable military systems (IVAS/SBMC public numbers), ATAK licensing, Snapdragon AR1 module estimates | D19 fails any row without a source | `contrib/cost/sources.md`: item, price, date, URL | ≥25 sourced rows | Simon | |
| H6 | **Map the competition.** One page each: Anduril EagleEye/Lattice, IVAS/SBMC, ATAK plugins, Shield AI Hivemind UI, consumer AR (Meta, Even, Rokid) | Market-gap slide and investor story | `contrib/market/<name>.md` | 6 pages, sources linked | Simon | |
| H7 | **Find people to interview.** ROTC cadets, veterans, drone hobbyists, Penn alumni in defense tech; draft the outreach note | ≥5 interviews by Dec 17 | `contrib/interviews/pipeline.md` (names only with their OK; no TTPs/CUI, see PLAN §7.1 guardrails) | 10 contacts, 5 booked | Simon | |
| H8 | **Draft the IRB application** for the HUD user study (PLAN §6) | IRB approval target Feb 19 | `contrib/irb/draft.md` | Draft reviewed by Alisha | Alisha | |
| H9 | **Do a paper HUD walkthrough.** Print the HUD states from `docs/spec/hud.md`; walk 3 people through the demo script and note where they hesitate | Early usability signal before any code | `contrib/hud/paper-test.md` | 3 sessions written up | Alisha | |
| H10 | **Source site imagery.** Find NAIP (USDA) imagery covering the Piatt County, IL demo site (origin 40.0700 N, 88.6300 W) with a stable download URL | Realistic camera basemap (D7) | `contrib/data/naip.md`: URL, tile id, license, sha256 | One verified tile | Simon | |
| C1 | **Code: TFLite export (D14).** Separate Python 3.12 venv, YOLOX 576×320 ONNX → TFLite fp32/fp16/int8, parity vs ORT | On-glasses inference numbers | `ml/export/` (own branch, PR to Anshuman) | Parity F1 ≥0.95 per variant | Anshuman | |
| C2 | **Code: Gazebo world (D17).** SDF world from the scenario origin, on a laptop with a GPU | Prettier camera for the final demo | `sim/gazebo/` (PR to Simon) | SDF lints; run documented | Simon | |

When a task needs code in a lane that is still locked, write the idea in `contrib/proposals/<name>.md` instead. The lane owner picks it up once it opens.
