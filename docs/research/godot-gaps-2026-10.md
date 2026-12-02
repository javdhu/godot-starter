# What Godot lacks against UE5 / Unity 6, and the OSS to fill it

Survey date 2026-10-23, against Godot master 81ab961f9 (4.8 beta) as pinned in `gda`. Six parallel surveys (rendering, animation, physics/AI, world/assets, audio/net/XR/media/UI, tooling) checked the engine first with `gda kb`/`gda api`/`gh pr`, then GitHub. Repo stars, licences, push and release dates are from `gh api` on the survey date. The rows in "Checked directly" were re-verified by hand. Anything marked *unverified* rests on a search snippet.

Quest column: **Q✓** works on the Mobile renderer on Quest 3, **Q~** partial or unprofiled, **Q✗** desktop only.

## Already native: do not add a library

- **Rendering:** texture mip streaming (#113429, merged 2026-08-27, "Texture2D Streamed" import). SDFGI, VoxelGI and LightmapGI. FSR1, FSR2.2 and MetalFX. Vulkan RT plumbing (#99119, merged 2026-01-27, API only, nothing renders with it yet).
- **Assets and geometry:** auto mesh LOD (meshoptimizer), ufbx FBX import, Manifold CSG, KTX2/Basis, and xatlas with the lightmapper.
- **Physics:** Jolt is the default 3D physics engine since 4.6, including SoftBody3D.
- **Animation:** IK (`TwoBoneIK3D`, `ChainIK3D` CCD/FABRIK/Jacobian, since 4.6), `RetargetModifier3D`, spring bones and animation compression.
- **Profiling:** Tracy, Perfetto and Instruments, compile-time only (`tracy=yes` / `perfetto=yes`).
- **Platform:** AccessKit accessibility (Android/iOS since 4.8 dev 7), ENet, WebSocket and WebRTC.
- **XR (OpenXR + vendors 5.2):** foveation (incl. eye-tracked), SpaceWarp, passthrough, scene, anchors, colocation, body/face/hand tracking.

## Tier 1: adopt now (mature integration exists, low effort)

| Gap vs UE/Unity | Use | Licence, state | Effort | Quest |
|---|---|---|---|---|
| Spatial audio: HRTF, occlusion, reflections (vs Steam Audio / Meta XR Audio in UE) | [godot-nexus-resonance](https://github.com/undomick/godot-nexus-resonance) on [Steam Audio](https://github.com/ValveSoftware/steam-audio) | MIT + Apache-2.0, v1.1.0 2026-09-17, ships Android arm64 `libphonon.so` | S–M | Q~ (bake reflections; realtime reflections cost CPU) |
| Terrain (vs Landscape) | [Terrain3D](https://github.com/TokisanGames/Terrain3D) | MIT, 4.4k★, v1.1.0-rc1 2026-10-17 | S (verify on 4.8) | Q~ |
| Behaviour trees / HSM (vs UE BT, StateTree) | [LimboAI](https://github.com/limbonaut/limboai) (+ [godot-statecharts](https://github.com/derkork/godot-statecharts)) | MIT, 3.1k★, v1.8.1 2026-08-20 | S | Q✓ |
| GOAP / HTN planning | [GdPlanningAI](https://github.com/WahahaYes/GdPlanningAI) | Apache-2.0, v0.3.0 2026-10-19, small | S | Q✓ |
| Rollback / prediction netcode (vs Iris, NGO prediction) | [netfox](https://github.com/foxssake/netfox) | MIT, 1.1k★, last release 2025-11-23, still pushed | S | Q✓ |
| Backend (vs EOS, UGS) | [Nakama](https://github.com/heroiclabs/nakama) + nakama-godot | Apache-2.0, v3.41 2026-09 | S | Q✓ |
| Foliage scatter (vs Foliage tool / PCG scatter) | [ProtonScatter](https://github.com/HungryProton/scatter) | MIT, 3k★, pushed 2026-09 | S | Q✓ (MultiMesh) |
| BSP / blockout level design | [func_godot](https://github.com/func-godot/func_godot_plugin) or [Cyclops](https://github.com/blackears/cyclopsLevelBuilder) | MIT | S | Q✓ |
| Crowd animation (VAT, vs UE AnimToTexture) | [Godot VAT plugin](https://github.com/antzGames/Godot_Vertex_Animation_Textures_Plugin) | MIT, v0.1.7 2026-08-23 | S | Q✓ |
| Gaussian splats | [GDGS](https://github.com/ReconWorldLab/godot-gaussian-splatting), with Brush/gsplat/COLMAP offline | MIT, v3.3.0 2026-07-30. Raster backend (beta) runs on Mobile and supports VR multiview | S | Q~ (raster backend beta, unprofiled) |
| Video playback beyond Theora | [gde_gozen](https://github.com/VoylinsGamedevJourney/gde_gozen) (FFmpeg) | **LGPL-2.1**, v9.7 2026-06-28 | S | Q~ (software decode; MediaCodec missing) |
| Lip sync | [Rhubarb](https://github.com/DanielSWolf/rhubarb-lip-sync) offline bake + [godot-baked-lipsync](https://github.com/fbcosentino/godot-baked-lipsync) | MIT addon, Rhubarb licence unclear | S | Q✓ |
| Input actions / rebinding (vs Enhanced Input) | [G.U.I.D.E](https://github.com/godotneers/G.U.I.D.E) | MIT, v0.15.0 2026-10-16 | S | Q✓ |
| Dialogue | [Dialogue Manager](https://github.com/nathanhoad/godot_dialogue_manager) | MIT, v4.1.0 2026-09 | S | Q✓ |
| Debug UI | [imgui-godot](https://github.com/pkdawson/imgui-godot) | MIT | S | Q✓ |
| Crash reporting | [sentry-godot](https://github.com/getsentry/sentry-godot) | MIT, v2.4.0 2026-10-21 | S | Q✓ |
| Local LLM NPCs | [NobodyWho](https://github.com/nobodywho-ooo/nobodywho) (llama.cpp) | **EUPL-1.2** (copyleft on distribution) | S | Q~ (small quantised models only) |
| Steam networking and relay | [GodotSteam](https://godotsteam.com/) | v4.23.2 2026-10-20 (GitHub repo is archived but still publishing releases) | S | Q✗ (Steam) |

## Tier 2: merge an open engine PR (carry it as a patch on the nightly)

These have working code against master. Carrying them as patches on our own nightly build is the cheapest way to close a big gap.

| Gap | PR | State | Quest |
|---|---|---|---|
| Lumen-class dynamic GI | [#119869 HDDAGI](https://github.com/godotengine/godot/pull/119869) and [#122999 screen-probe GI](https://github.com/godotengine/godot/pull/122999) (draft) | open, updated 2026-08-30 / 10-07 | Q✗ |
| FSR3, plus a plugin hook so XeSS and DLSS (Streamline) can ship as GDExtensions | [#111631](https://github.com/godotengine/godot/pull/111631), [#114670](https://github.com/godotengine/godot/pull/114670) | open | Q✗ |
| TAA quality | [#123844](https://github.com/godotengine/godot/pull/123844) | open, 2026-10-02 | Q✗ (no TAA on Mobile) |
| Mesh shaders (prerequisite for virtual geometry) | [#88934](https://github.com/godotengine/godot/pull/88934) | open, 2026-09-18 | Q✗ |
| Deterministic manual physics stepping (rollback with physics) | [#116230](https://github.com/godotengine/godot/pull/116230) | open, 2026-08-15 | Q✓ |
| Navmesh cost areas | [#118005](https://github.com/godotengine/godot/pull/118005) | open, 2026-05-08 | Q✓ |
| VP9/WebM, H.264 via Vulkan Video, FFmpeg movie writer | [#119299](https://github.com/godotengine/godot/pull/119299), [#110309](https://github.com/godotengine/godot/pull/110309) (draft), [#124802](https://github.com/godotengine/godot/pull/124802) (draft) | open | Q~ |
| Volumetric soft bodies | [#116570](https://github.com/godotengine/godot/pull/116570) | open | Q~ |
| Kusudama IK joint limits | [#116456](https://github.com/godotengine/godot/pull/116456) (draft) | open | Q✓ |

## Tier 3: build on a strong library (no good Godot integration yet)

| Gap | Library | Existing Godot work | Route, effort | Quest |
|---|---|---|---|---|
| Motion matching (vs UE Pose Search) | [orangeduck/Motion-Matching](https://github.com/orangeduck/Motion-Matching) (reference), O3DE MotionMatching gem | [godot-motion-matching](https://github.com/GuilhermeGSousa/godot-motion-matching) MIT, last release 2025-03 (4.4); [gmm](https://github.com/nexarioneo/gmm) new (4.7+) | Harden or fork the GDExtension; learned MM via ONNX later. M → L | Q~ |
| Active ragdoll / physical characters | Jolt constraint motors (Jolt 5.6.0) | kickback (28★, unverified) | Expose Jolt motors as a SkeletonModifier3D. M–L | Q~ |
| Destruction (vs Chaos) | [NVIDIA Blast](https://github.com/NVIDIAGameWorks/Blast) v5.1.0 2026-09-28 (licence not SPDX: check) | [VoronoiShatter](https://github.com/robertvaradan/voronoishatter) MIT (offline/runtime Voronoi) | VoronoiShatter now. Blast stress graph on Jolt as a GDExtension. L–XL | Q~ |
| Modern vehicles | Jolt `VehicleConstraint` | none | Module (needs Jolt internals). L | Q✓ |
| 2D physics, determinism, liquids | [Rapier](https://github.com/appsinacup/godot-rapier-physics) addon (MIT, v0.36.0 2026-10-02); [Box2D v3.2](https://github.com/erincatto/box2d) (2026-10-19) | Rapier addon exists; godot-box2d archived | Adopt Rapier (S). New Box2D v3 extension: M–L | Q✓ |
| Virtual geometry (vs Nanite) | [meshoptimizer v1.3](https://github.com/zeux/meshoptimizer) clusters, [niagara](https://github.com/zeux/niagara) as reference renderer | none | Offline cluster/LOD-DAG build (M), then a GPU culling + visibility pass on RenderingDevice (XL) | Q✗ runtime, Q✓ offline LODs |
| HW ray-traced GI/DI on the merged RT API | NVIDIA RTXDI/NRD (licences need checking), Intel OIDN (Apache-2.0) | none | CompositorEffect / fork. XL | Q✗ |
| Impostors / auto-HLOD | meshoptimizer + an octahedral impostor baker | existing impostor addons are dead or v0.1 | Editor baker wired into visibility ranges. M–L | Q✓ (main Quest draw-call win) |
| World partition / streaming | none standalone | [Open World Database](https://github.com/DigitallyTailored/Godot-Open-World-Database) (warns it can delete nodes) | Cell grid + async ResourceLoader + per-cell HLOD. L–XL | Q~ |
| PCG graph (vs UE PCG) | none | small graph plugins, early | XL | Q✓ |
| ECS at Mass/DOTS scale | Bevy ECS, flecs v4.1.6, EnTT | [godot-bevy](https://github.com/bytemeadow/godot-bevy) Apache-2.0 v0.12.0 2026-09-12 | Adopt godot-bevy (Rust) M; flecs bridge L | Q✓ (Android build unverified) |
| Modding sandbox | wasm3 / WAMR (interpreters; Wasmtime JIT unlikely on Quest) | none; [lua-gdextension](https://github.com/gilzoide/lua-gdextension) MIT for Lua | Wasm GDExtension L; Lua S | Q✓ |
| Spatial UI in HTML/CSS (vs UMG/UI Toolkit) | [RmlUi 6.3](https://github.com/mikke89/RmlUi) MIT | [Godot-RmlUi](https://github.com/ghsoares/Godot-RmlUi) v0.0.1, 28★ | Harden. M | Q✓ |
| Hardware video decode on Quest | Android MediaCodec | none | Zero-copy into a texture. L | Q✓ |
| Voice chat | [Opus](https://github.com/xiph/opus) | libopus asset (18★, 4.1) | Encoder + jitter buffer over MultiplayerPeer. M | Q✓ |
| QUIC / Valve sockets transport | msquic, [GameNetworkingSockets](https://github.com/ValveSoftware/GameNetworkingSockets) BSD-3 | steam-multiplayer-peer (Steam only) | MultiplayerPeerExtension. M–L | Q~ |
| Replication at Iris level (priority, quantisation, bandwidth budget) | none | none | XL | Q✓ |
| Audio-driven facial animation | [Audio2Face-3D SDK](https://github.com/NVIDIA/Audio2Face-3D-SDK) (MIT code, NVIDIA model licence, CUDA) | none | Offline bake to ARKit-52 curves on the box. M | Q✓ (baked) |
| Mocap from video | [GVHMR](https://github.com/zju3dv/GVHMR), [4D-Humans](https://github.com/shubham-goel/4D-Humans) MIT | none | SMPL → SkeletonProfile pipeline on the box. M | Q✓ (offline) |
| Character creator (vs MetaHuman) | [MPFB2](https://github.com/makehumancommunity/mpfb2), [Anny](https://github.com/naver/anny) (licences "Other": check) | [humanizer](https://github.com/NitroxNova/humanizer) AGPL-3.0 | Offline pipeline + morph addon. M–L | Q~ |
| Sequencer / cinematics | none credible | none | Editor plugin on Animation tracks. XL | Q✓ |
| GPU VFX graph (vs Niagara / VFX Graph) | none | none | Node editor generating particle shaders. XL | Q~ |
| Interaction SDK and MRUK on Quest | (Meta SDKs are proprietary) | [godot-xr-tools](https://github.com/GodotVR/godot-xr-tools) 4.6.0-dev2; vendors has `fb_scene` but no room-model API | Hand-pose grab/poke on XR Tools (L). MRUK-style API over `fb_scene` (M). Haptics PCM, visemes, env raycast and microgestures are not wrapped by vendors (checked 2026-10-18) → vendors PR (M) | Q✓ |

## Not worth it

- **ozz-animation:** it would replace Godot's own mixer for little gain.
- **OSS audio middleware** (miniaudio/SoLoud as an FMOD/Wwise stand-in): it duplicates AudioServer.
- **CEF UI (gdcef):** there is no Android build.
- **Hair strands (TressFX-Godot):** desktop GPU only.
- **FSR4:** it is D3D12-only until AMD ships a Vulkan version.
- **USD runtime:** convert USD to glTF offline instead.

## Recommended order for our VR work (Quest-first)

1. **Spatial audio:** Nexus Resonance on Quest. Measure the CPU cost with baked reflections.
2. **AI:** LimboAI and GdPlanningAI. Add netfox if the project is multiplayer.
3. **Draw-call reduction:** impostor/HLOD baker plus texture streaming (native), the biggest Quest frame-time lever.
4. **Interaction:** a vendors PR for haptics PCM and env raycast, plus hand-pose grab/poke on XR Tools.
5. **Characters:** motion matching (harden gmm or godot-motion-matching) plus active ragdoll on Jolt motors.

For desktop quality, carry these patches on the nightly: HDDAGI (#119869), FSR3 with the upscaler hook (#111631, #114670), and TAA (#123844).

## Checked directly (beyond the surveys)

- All PR states in Tier 2, plus #113429 merged and #99119 merged (`gh pr view`, 2026-10-23).
- Nexus Resonance v1.1.0 ships `bin/android/arm64-v8a/libphonon.so`.
- GDGS README: Raster backend (3.2.0-beta, 2026-07-24) supports Mobile/Compatibility, MSAA, VR and multiview.
- Jolt has been the default since 4.6 (blog 2026-01-26). Texture streaming arrived in 4.8 dev 5 (blog 2026-09-10).
- Licence, stars, archive state and latest release for every repo in Tier 1, plus Blast, VoronoiShatter, godot-bevy, Rapier, Box2D, meshoptimizer, RmlUi and Godot-RmlUi.

**Unverified:**
- The licences for Rhubarb, MPFB2, Anny, Blast and the NVIDIA RTX SDKs.
- Android builds of godot-bevy, msquic and GameNetworkingSockets.
- Quest frame cost of every Q~ item; none were profiled on a headset.
