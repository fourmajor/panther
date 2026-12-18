#pragma once
// Minimal synthetic example scene illustrating the 4-function Metal scene contract.
// Session-specific scenes live outside Git (e.g. ~/Library/Application Support/Panther/procedural-video/<session>/scenes.hpp).
#include "kit.hpp"

inline void buildActStatic(int /*act*/, MeshBuilder& mesh) {
    RNG rng(1337ULL);
    buildGothicHallShell(mesh, rng, MAT_STONE_FLOOR, MAT_GLASS_MOON, true);
    addChalice(mesh, {0.15f, 0.0f, 1.45f}, 1.0f, 0.0f, 0.0f, 0.4f, MAT_SILVER, true);
    addEwer(mesh, {0.52f, 0.0f, 1.32f}, 1.0f, -0.5f, MAT_SILVER);
    addBrazierBase(mesh, {-1.65f, 0.0f, -1.25f}, MAT_IRON);
}

inline void buildActDynamic(int /*act*/, MeshBuilder& mesh, std::vector<LightCPU>& lights, float t, float /*fxPulse*/) {
    addFlameCluster(mesh, {-1.65f, 1.02f, -1.25f}, t, 0.3f, 0.9f);
    addCandle(mesh, {-0.18f, 0.0f, 1.38f}, 0.24f, 0.022f, t, 1.1f, true);
    lights.push_back({6.5f, 5.0f, -0.4f, 0.35f, 0.42f, 0.68f, 1.00f, 240.0f, -0.86f, -0.44f, -0.22f, 0.34f});
    lights.push_back({-1.65f, 1.42f, -1.25f, 0.14f, 1.00f, 0.44f, 0.12f, 26.0f, 0, -1, 0, -2.0f});
    lights.push_back({-0.18f, 0.32f, 1.38f, 0.06f, 1.00f, 0.54f, 0.18f, 5.5f, 0, -1, 0, -2.0f});
}

inline ShotEval evaluateShot(float t) {
    ShotEval s{};
    float u = clampf(t / 10.0f, 0.0f, 1.0f);
    s.act = 0;
    s.camPos = {lerp(0.65f, -0.35f, u), lerp(0.55f, 1.15f, u), lerp(2.85f, 2.15f, u)};
    s.camTarget = {0.10f, lerp(0.28f, 0.85f, u), lerp(1.35f, -0.65f, u)};
    s.fovDeg = 44.0f;
    s.focusDist = length(float3{0.15f, 0.20f, 1.45f} - s.camPos);
    s.aperture = 0.022f;
    s.exposure = 1.25f;
    s.fogDensity = 0.014f;
    s.mistTint = {0.22f, 0.52f, 0.78f};
    s.mistCenter = {0.0f, 0.8f, -0.8f};
    s.mistIntensity = 0.05f;
    s.mood = 0.0f;
    return s;
}

inline std::vector<KeyframeSpec> sessionKeyframes() {
    return {{"kf01_open", 1.0f}, {"kf02_mid", 5.0f}, {"kf03_end", 9.0f}};
}
