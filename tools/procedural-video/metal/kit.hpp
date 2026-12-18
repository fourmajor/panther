#pragma once
#include <string>
#include <vector>
#include "math_mesh.hpp"

struct alignas(16) LightCPU {
    float px, py, pz, radius;
    float cr, cg, cb, intensity;
    float dx, dy, dz, spotCos;
};

struct ShotEval {
    int act; // Static-BVH cache key (0..N); static geometry rebuilds only when act changes
    float3 camPos, camTarget;
    float fovDeg, aperture, focusDist;
    float exposure, fogDensity, fxPulse;
    float3 mistTint, mistCenter;
    float mistIntensity;
    float mood; // 0=cool moon, 1=hellfire/combat, 2=candlelight, 3=umbral/arcane, 4=golden dawn
};

struct KeyframeSpec {
    std::string name;
    float time;
};

enum HeroArchetype : int {
    HERO_HOODED_TRAVELER = 0, // Hooded cloak, shoulder mantle, belt, curved sabre scabbard
    HERO_PALADIN_PLATE   = 1, // Fluted plate armor, pauldrons, crested helm, tower shield, radiant greatsword
    HERO_CAVALIER_PLUMED = 2, // Centered wide-brimmed plumed cavalier hat, upturned collar, swept-hilt rapier
    HERO_ARISTOCRAT_GOWN = 3, // Pleated velvet hourglass gown, gilded sash, Medici collar, circlet, outstretched hand
    HERO_HOODED_WITCH    = 4, // Draped shawl, centered silver-banded pointed hat, gnarled lantern staff
};

static inline float sstep(float e0, float e1, float x) {
    float t = clampf((x - e0) / (e1 - e0), 0.0f, 1.0f);
    return t * t * (3.0f - 2.0f * t);
}

static inline float3 bezier3(float3 p0, float3 p1, float3 p2, float3 p3, float t) {
    float u = 1.0f - t;
    return p0*(u*u*u) + p1*(3*u*u*t) + p2*(3*u*t*t) + p3*(t*t*t);
}

// =========================================================================
// REUSABLE PARAMETRIC ARCHITECTURE, PROP, CHARACTER & CREATURE BUILDERS
// =========================================================================
inline void addBone(MeshBuilder& mesh, float3 a, float3 b, float rad, float bow, float3 bowDir, uint32_t mat) {
    float3 mid = (a + b) * 0.5f + normalize(bowDir) * bow;
    std::vector<float3> pts; std::vector<float> rads;
    for (int i = 0; i <= 10; i++) {
        float t = float(i) / 10.0f, u = 1.0f - t;
        pts.push_back(a*(u*u) + mid*(2*u*t) + b*(t*t));
        rads.push_back(rad * (1.0f + 0.65f*std::exp(-t*t*28.0f) + 0.65f*std::exp(-(1-t)*(1-t)*28.0f)));
    }
    mesh.addTube(pts, rads, 9, mat, true, 1.0f, 0.14f);
}

inline void addCurvedRib(MeshBuilder& mesh, float3 p0, float3 p1, float3 p2, float3 p3, float r0, float r1, int steps, int segs, uint32_t mat, float ovalY = 0.65f) {
    std::vector<float3> pts; std::vector<float> rads;
    for (int i = 0; i <= steps; i++) {
        float t = float(i) / steps;
        pts.push_back(bezier3(p0, p1, p2, p3, t));
        rads.push_back(r0 * (1.0f - t) + r1 * t);
    }
    mesh.addTube(pts, rads, segs, mat, true, ovalY, 0.10f);
}

inline void addChalice(MeshBuilder& mesh, float3 base, float scale, float tiltX, float tiltZ, float yaw, uint32_t mat, bool fillLiquid = false) {
    std::vector<float2> prof = {
        {0.001f, 0.00f}, {0.068f, 0.00f}, {0.065f, 0.012f}, {0.042f, 0.024f},
        {0.018f, 0.038f}, {0.014f, 0.085f}, {0.028f, 0.105f}, {0.015f, 0.122f},
        {0.026f, 0.140f}, {0.064f, 0.175f}, {0.078f, 0.235f}, {0.082f, 0.275f},
        {0.076f, 0.278f}, {0.066f, 0.235f}, {0.045f, 0.175f}, {0.002f, 0.155f}
    };
    for (auto& pt : prof) { pt.x *= scale; pt.y *= scale; }
    mesh.addLathe(base, prof, 24, mat, tiltX, tiltZ, yaw);
    if (fillLiquid) {
        std::vector<float2> liq = {{0.001f, 0.16f*scale}, {0.064f*scale, 0.228f*scale}, {0.001f, 0.228f*scale}};
        mesh.addLathe(base, liq, 20, MAT_BLOOD_LIQUID, tiltX, tiltZ, yaw);
    }
}

inline void addEwer(MeshBuilder& mesh, float3 base, float scale, float yaw, uint32_t mat) {
    std::vector<float2> prof = {
        {0.001f, 0.00f}, {0.078f, 0.00f}, {0.072f, 0.02f}, {0.042f, 0.045f},
        {0.095f, 0.11f}, {0.112f, 0.19f}, {0.092f, 0.27f}, {0.042f, 0.33f},
        {0.036f, 0.39f}, {0.058f, 0.44f}, {0.052f, 0.445f}, {0.030f, 0.39f}
    };
    for (auto& pt : prof) { pt.x *= scale; pt.y *= scale; }
    mesh.addLathe(base, prof, 22, mat, 0, 0, yaw);
    auto X = [&](float3 p) { return rotY(p * scale, yaw) + base; };
    addCurvedRib(mesh, X({0.042f, 0.40f, 0}), X({0.14f, 0.43f, 0}), X({0.16f, 0.24f, 0}), X({0.098f, 0.17f, 0}),
                 0.011f*scale, 0.009f*scale, 10, 7, mat, 1.0f);
}

inline void addBrazierBase(MeshBuilder& mesh, float3 base, uint32_t ironMat) {
    for (int k = 0; k < 3; k++) {
        float a = k * 2.094395f + 0.4f;
        float3 dir{std::cos(a), 0, std::sin(a)};
        addCurvedRib(mesh, base + dir*0.34f, base + dir*0.26f + float3(0,0.45f,0),
                     base + dir*0.12f + float3(0,0.78f,0), base + dir*0.24f + float3(0,1.08f,0),
                     0.024f, 0.018f, 9, 7, ironMat, 1.0f);
    }
    std::vector<float2> bowl = {{0.001f,0.88f},{0.16f,0.90f},{0.28f,1.02f},{0.34f,1.14f},{0.31f,1.16f},{0.24f,1.04f},{0.02f,0.98f}};
    mesh.addLathe(base, bowl, 18, ironMat);
}

inline void addFlameCluster(MeshBuilder& mesh, float3 base, float time, float seedOff, float scale = 1.0f, uint32_t flameMat = MAT_FLAME) {
    for (int f = 0; f < 5; f++) {
        float fa = f * 1.2566f + seedOff;
        float rad = (f == 0) ? 0.0f : 0.10f * scale;
        float swayX = 0.045f * scale * std::sin(time * (6.2f + f * 1.3f) + seedOff + f);
        float swayZ = 0.035f * scale * std::cos(time * (5.5f + f * 1.1f) + seedOff + f * 2.1f);
        float h = (f == 0 ? 0.46f : 0.34f) * scale * (0.88f + 0.22f * std::sin(time * 9.5f + f * 1.7f + seedOff));
        float3 f0 = base + float3(std::cos(fa) * rad, 0.0f, std::sin(fa) * rad);
        addCurvedRib(mesh, f0, f0 + float3(swayX*0.4f, h*0.38f, swayZ*0.4f),
                     f0 + float3(-swayX*0.5f, h*0.74f, swayZ*0.8f), f0 + float3(swayX*1.2f, h, swayZ*1.1f),
                     (f == 0 ? 0.105f : 0.068f) * scale, 0.006f * scale, 7, 7, flameMat, 1.0f);
    }
}

inline void addCandle(MeshBuilder& mesh, float3 base, float height, float rad, float time, float seedOff, bool lit = true) {
    std::vector<float2> wax = {
        {0.001f, 0.0f}, {rad*1.15f, 0.0f}, {rad, height*0.15f}, {rad*0.96f, height*0.92f},
        {rad*0.78f, height}, {0.002f, height*0.96f}
    };
    mesh.addLathe(base, wax, 12, MAT_WAX_CANDLE);
    if (lit) {
        float sw = 0.006f * std::sin(time * 10.5f + seedOff);
        float h = 0.048f * (0.88f + 0.2f * std::sin(time * 14.0f + seedOff * 1.9f));
        float3 f0 = base + float3(0, height + 0.003f, 0);
        addCurvedRib(mesh, f0, f0 + float3(sw*0.5f, h*0.45f, 0), f0 + float3(-sw*0.4f, h*0.8f, 0),
                     f0 + float3(sw, h, 0), rad * 0.45f, 0.002f, 5, 6, MAT_FLAME, 1.0f);
    }
}

inline void addGothicArch(MeshBuilder& mesh, float zPos, float span, float springY, float apexY, float thick, uint32_t mat) {
    for (float sgn : {-1.0f, 1.0f}) {
        addCurvedRib(mesh, {sgn*span, springY, zPos}, {sgn*span*0.92f, springY+(apexY-springY)*0.55f, zPos},
                     {sgn*span*0.35f, apexY-0.12f, zPos}, {0.0f, apexY, zPos}, thick, thick*0.85f, 12, 8, mat, 1.2f);
    }
}

// Sculpted Gothic Hall Shell (beveled flagstones, ashlar walls, vaulted arches, lancet window, fluted columns)
inline void buildGothicHallShell(MeshBuilder& mesh, RNG& rng, uint32_t floorMat, uint32_t skyMat, bool withWindow = true) {
    const int NX = 14, NZ = 16;
    float tileW = 0.68f, tileD = 0.68f, xStart = -NX * tileW * 0.5f, zStart = -3.8f;
    for (int iz = 0; iz < NZ; iz++) {
        float stagger = (iz & 1) ? tileW * 0.35f : 0.0f;
        for (int ix = 0; ix < NX; ix++) {
            float cx = xStart + (ix + 0.5f) * tileW + stagger;
            float cz = zStart + (iz + 0.5f) * tileD;
            if (std::fabs(cx) > 4.6f) continue;
            mesh.addBeveledBox({cx, -0.05f + rng.range(-0.007f, 0.007f), cz},
                               {tileW*0.485f, 0.052f, tileD*0.485f}, floorMat, 0.014f, rng.range(-0.014f, 0.014f));
        }
    }
    mesh.addQuad({-5.0f,-0.018f,-4.2f}, {5.0f,-0.018f,-4.2f}, {5.0f,-0.018f,7.5f}, {-5.0f,-0.018f,7.5f}, floorMat);
    mesh.addQuad({-4.6f,0,-3.5f}, {4.6f,0,-3.5f}, {4.6f,6.6f,-3.5f}, {-4.6f,6.6f,-3.5f}, MAT_STONE_WALL);
    mesh.addQuad({-4.3f,0,7.2f}, {-4.3f,0,-3.6f}, {-4.3f,6.6f,-3.6f}, {-4.3f,6.6f,7.2f}, MAT_STONE_WALL);
    mesh.addQuad({4.6f,0,7.2f}, {-4.6f,0,7.2f}, {-4.6f,6.6f,7.2f}, {4.6f,6.6f,7.2f}, MAT_STONE_WALL);
    mesh.addQuad({-4.6f,6.2f,-3.6f}, {4.6f,6.2f,-3.6f}, {4.6f,6.2f,7.2f}, {-4.6f,6.2f,7.2f}, MAT_STONE_WALL);

    if (withWindow) {
        mesh.addBeveledBox({4.35f, 0.7f, 1.8f}, {0.22f, 0.72f, 5.5f}, MAT_STONE_WALL, 0.02f);
        mesh.addBeveledBox({4.35f, 5.85f, 1.8f}, {0.22f, 0.65f, 5.5f}, MAT_STONE_WALL, 0.02f);
        mesh.addBeveledBox({4.35f, 3.3f, -2.5f}, {0.22f, 2.0f, 1.35f}, MAT_STONE_WALL, 0.02f);
        mesh.addBeveledBox({4.35f, 3.3f, 4.2f}, {0.22f, 2.0f, 3.05f}, MAT_STONE_WALL, 0.02f);
        for (float mz : {-0.45f, 0.45f}) mesh.addBeveledBox({4.25f, 3.3f, mz}, {0.07f, 1.95f, 0.055f}, MAT_STONE_WALL, 0.015f);
        for (float my : {2.65f, 3.85f}) mesh.addBeveledBox({4.25f, my, 0.0f}, {0.065f, 0.055f, 1.25f}, MAT_STONE_WALL, 0.015f);
        for (float sgn : {-1.0f, 1.0f}) {
            addCurvedRib(mesh, {4.18f, 4.0f, sgn*1.15f}, {4.18f, 4.75f, sgn*0.95f},
                         {4.18f, 5.15f, sgn*0.35f}, {4.18f, 5.22f, 0.0f}, 0.09f, 0.08f, 8, 7, MAT_STONE_WALL);
        }
        mesh.addQuad({5.2f,1.1f,-2.0f}, {5.2f,1.1f,2.0f}, {5.2f,5.7f,2.0f}, {5.2f,5.7f,-2.0f}, skyMat);
    } else {
        mesh.addQuad({4.3f,0,-3.6f}, {4.3f,0,7.2f}, {4.3f,6.6f,7.2f}, {4.3f,6.6f,-3.6f}, MAT_STONE_WALL);
    }

    for (float cz : {-2.4f, 0.3f, 3.1f}) {
        for (float cx : {-3.25f, 3.25f}) {
            mesh.addBeveledBox({cx, 0.16f, cz}, {0.42f, 0.16f, 0.42f}, MAT_STONE_WALL, 0.025f);
            mesh.addBeveledBox({cx, 0.38f, cz}, {0.34f, 0.08f, 0.34f}, MAT_STONE_WALL, 0.02f);
            std::vector<float2> colProf = {{0.27f,0.44f},{0.25f,0.55f},{0.24f,4.25f},{0.28f,4.45f},{0.38f,4.65f}};
            mesh.addLathe({cx, 0.0f, cz}, colProf, 20, MAT_STONE_WALL, 0, 0, 0, 0.055f, 12);
            mesh.addBeveledBox({cx, 4.75f, cz}, {0.42f, 0.12f, 0.42f}, MAT_STONE_WALL, 0.02f);
        }
        addGothicArch(mesh, cz, 3.25f, 4.45f, 6.05f, 0.15f, MAT_STONE_WALL);
    }
}

inline void addHeroSilhouette(MeshBuilder& mesh, float3 base, float yaw, int style, float animPhase, bool seated = false) {
    auto X = [&](float3 p) { return rotY(p, yaw) + base; };
    float yOff = seated ? -0.40f : 0.0f;

    if (style == HERO_ARISTOCRAT_GOWN) {
        std::vector<float2> gown = {
            {0.48f, 0.00f}, {0.44f, 0.24f}, {0.34f, 0.62f}, {0.15f, 0.96f},
            {0.18f, 1.15f}, {0.23f, 1.36f}, {0.10f, 1.44f}, {0.055f, 1.50f}
        };
        mesh.addLathe(base, gown, 32, MAT_VELVET, 0, 0, yaw, 0.06f, 14);
        std::vector<float2> sash = {{0.165f, 0.94f}, {0.170f, 0.99f}, {0.165f, 1.02f}};
        mesh.addLathe(base, sash, 24, MAT_GOLD, 0, 0, yaw);
        mesh.addSphere(X({-0.21f, 1.34f, 0.0f}), 0.095f, 12, 10, MAT_VELVET, {1.1f, 0.95f, 1.05f});
        mesh.addSphere(X({ 0.21f, 1.34f, 0.0f}), 0.095f, 12, 10, MAT_VELVET, {1.1f, 0.95f, 1.05f});
        addCurvedRib(mesh, X({-0.16f, 1.38f, -0.04f}), X({-0.22f, 1.58f, -0.09f}),
                     X({0.0f, 1.72f, -0.11f}), X({0.22f, 1.58f, -0.09f}), 0.032f, 0.032f, 12, 8, MAT_CLOAK_DARK, 0.45f);
        addCurvedRib(mesh, X({-0.16f, 1.40f, -0.03f}), X({-0.23f, 1.60f, -0.08f}),
                     X({0.0f, 1.75f, -0.10f}), X({0.23f, 1.60f, -0.08f}), 0.010f, 0.010f, 12, 6, MAT_GOLD, 1.0f);
        mesh.addSphere(X({0.0f, 1.58f, 0.01f}), 0.096f, 16, 14, MAT_BONE, {0.86f, 1.14f, 0.96f});
        mesh.addSphere(X({0.0f, 1.63f, -0.035f}), 0.102f, 14, 12, MAT_CLOAK_DARK, {0.98f, 1.06f, 1.08f});
        for (float hx : {-0.08f, -0.03f, 0.03f, 0.08f}) {
            addCurvedRib(mesh, X({hx, 1.62f, -0.08f}), X({hx*1.4f, 1.44f, -0.13f}),
                         X({hx*1.6f, 1.24f, -0.15f}), X({hx*1.3f, 1.08f, -0.14f}), 0.034f, 0.016f, 8, 6, MAT_CLOAK_DARK, 0.8f);
        }
        std::vector<float2> circ = {{0.098f, 0.00f}, {0.102f, 0.024f}, {0.096f, 0.032f}};
        mesh.addLathe(X({0.0f, 1.64f, 0.0f}), circ, 20, MAT_SILVER, -0.12f, 0.0f, yaw);
        for (int p = -4; p <= 4; p++) {
            float a = p * 0.22f;
            mesh.addSphere(X({std::sin(a)*0.095f, 1.43f - std::cos(a)*0.02f, std::cos(a)*0.085f}), 0.010f, 6, 5, MAT_SILVER);
        }
        float lift = 0.16f * (1.0f - animPhase);
        addCurvedRib(mesh, X({0.21f, 1.32f, 0.02f}), X({0.27f, 1.15f + lift*0.4f, 0.18f}),
                     X({0.22f, 1.12f + lift*0.8f, 0.42f}), X({0.14f, 1.14f + lift, 0.56f}),
                     0.044f, 0.022f, 10, 8, MAT_VELVET, 1.0f);
        mesh.addSphere(X({0.13f, 1.14f + lift, 0.59f}), 0.030f, 8, 6, MAT_BONE, {0.8f, 0.6f, 1.4f});
        addCurvedRib(mesh, X({-0.21f, 1.32f, 0.02f}), X({-0.26f, 1.12f, 0.08f}),
                     X({-0.18f, 0.98f, 0.18f}), X({-0.08f, 0.96f, 0.20f}), 0.042f, 0.022f, 8, 8, MAT_VELVET, 1.0f);
        return;
    }

    uint32_t coatMat = (style == HERO_PALADIN_PLATE) ? MAT_SILVER : MAT_CLOAK_DARK;
    uint32_t trimMat = (style == HERO_PALADIN_PLATE) ? MAT_GOLD : (style == HERO_CAVALIER_PLUMED ? MAT_VELVET : MAT_IRON);
    if (!seated) {
        std::vector<float2> coat = {
            {0.34f, 0.08f}, {0.30f, 0.44f}, {0.20f, 0.90f}, {0.24f, 1.24f}, {0.28f, 1.38f}, {0.14f, 1.46f}
        };
        mesh.addLathe(base, coat, 28, coatMat, 0, 0, yaw, 0.045f, 12);
        std::vector<float2> mantle = {{0.33f, 1.14f}, {0.31f, 1.30f}, {0.25f, 1.42f}, {0.13f, 1.47f}};
        mesh.addLathe(base, mantle, 28, coatMat, 0, 0, yaw, 0.05f, 10);
        std::vector<float2> belt = {{0.215f, 0.88f}, {0.220f, 0.95f}, {0.215f, 0.96f}};
        mesh.addLathe(base, belt, 24, MAT_WOOD, 0, 0, yaw);
        mesh.addBeveledBox(X({0.0f, 0.92f, 0.22f}), {0.045f, 0.042f, 0.015f}, MAT_GOLD, 0.005f, yaw);
        mesh.addBeveledBox(X({-0.11f, 0.12f, 0.02f}), {0.065f, 0.12f, 0.11f}, MAT_IRON, 0.02f, yaw);
        mesh.addBeveledBox(X({ 0.11f, 0.12f, 0.02f}), {0.065f, 0.12f, 0.11f}, MAT_IRON, 0.02f, yaw);
    } else {
        std::vector<float2> coat = {{0.29f, 0.44f}, {0.24f, 0.72f}, {0.26f, 0.98f}, {0.28f, 1.06f}, {0.13f, 1.14f}};
        mesh.addLathe(base, coat, 28, coatMat, 0, 0, yaw, 0.045f, 12);
        for (float sgn : {-1.0f, 1.0f}) {
            mesh.addSphere(X({sgn*0.24f, 1.02f, 0.02f}), 0.088f, 12, 10, coatMat, {1.1f, 0.9f, 1.05f});
            addCurvedRib(mesh, X({sgn*0.24f, 1.00f, 0.04f}), X({sgn*0.26f, 0.84f, 0.16f}),
                         X({sgn*0.20f, 0.80f, 0.30f}), X({sgn*0.14f, 0.81f, 0.42f}), 0.048f, 0.032f, 8, 8, coatMat, 1.0f);
        }
    }
    if (style != HERO_PALADIN_PLATE && !seated) {
        mesh.addSphere(X({-0.25f, 1.37f, 0.0f}), 0.095f, 12, 10, coatMat, {1.15f, 0.85f, 1.05f});
        mesh.addSphere(X({ 0.25f, 1.37f, 0.0f}), 0.095f, 12, 10, coatMat, {1.15f, 0.85f, 1.05f});
        mesh.addSphere(X({0.0f, 1.41f, 0.17f}), 0.026f, 8, 6, trimMat);
    }
    for (float cx : {-0.14f, 0.0f, 0.14f}) {
        addCurvedRib(mesh, X({cx, 1.40f + yOff, -0.10f}), X({cx*1.2f, 1.06f + yOff, -0.22f - 0.05f*animPhase}),
                     X({cx*1.45f, 0.62f + yOff, -0.32f - 0.08f*animPhase}), X({cx*1.65f, 0.18f + std::max(0.0f, yOff), -0.38f}),
                     0.11f, 0.16f, 10, 8, (style == HERO_PALADIN_PLATE) ? MAT_VELVET : MAT_CLOAK_DARK, 0.28f);
    }

    float hy = 1.60f + yOff;
    if (style == HERO_HOODED_TRAVELER || style == HERO_HOODED_WITCH) {
        std::vector<float2> cowl = {{0.22f, -0.16f}, {0.18f, -0.06f}, {0.16f, 0.04f}, {0.13f, 0.14f}, {0.02f, 0.19f}};
        mesh.addLathe(X({0.0f, hy, -0.02f}), cowl, 24, MAT_CLOAK_DARK, -0.10f, 0.0f, yaw, 0.03f, 8);
        mesh.addSphere(X({0.0f, hy - 0.01f, 0.055f}), 0.088f, 12, 10, MAT_SHADOW_VOID, {0.86f, 0.96f, 0.72f});
        if (style == HERO_HOODED_WITCH) {
            std::vector<float2> hat = {
                {0.34f, 0.05f}, {0.32f, 0.07f}, {0.145f, 0.10f}, {0.125f, 0.18f},
                {0.085f, 0.30f}, {0.042f, 0.42f}, {0.010f, 0.50f}
            };
            mesh.addLathe(X({0.0f, hy + 0.02f, 0.0f}), hat, 24, MAT_CLOAK_DARK, -0.14f, 0.10f, yaw, 0.03f, 6);
            std::vector<float2> band = {{0.148f, 0.095f}, {0.144f, 0.125f}};
            mesh.addLathe(X({0.0f, hy + 0.02f, 0.0f}), band, 20, MAT_SILVER, -0.14f, 0.10f, yaw);
            addCurvedRib(mesh, X({0.38f, 0.0f, 0.16f}), X({0.40f, 0.65f, 0.18f}),
                         X({0.33f, 1.35f, 0.22f}), X({0.46f, 1.92f, 0.28f}), 0.025f, 0.016f, 12, 8, MAT_WOOD, 1.0f);
            addCurvedRib(mesh, X({0.46f, 1.92f, 0.28f}), X({0.52f, 2.04f, 0.32f}),
                         X({0.44f, 2.10f, 0.34f}), X({0.36f, 2.00f, 0.30f}), 0.016f, 0.010f, 8, 6, MAT_WOOD, 1.0f);
            mesh.addSphere(X({0.41f, 1.96f, 0.30f}), 0.036f, 10, 8, MAT_GHOST_GLOW);
        } else {
            addCurvedRib(mesh, X({-0.23f, 0.92f+yOff, -0.02f}), X({-0.29f, 0.68f+yOff, -0.22f}),
                         X({-0.31f, 0.45f+yOff, -0.44f}), X({-0.28f, 0.25f+yOff, -0.64f}), 0.024f, 0.014f, 8, 7, MAT_IRON, 0.6f);
            mesh.addSphere(X({-0.22f, 0.96f+yOff, 0.03f}), 0.028f, 8, 6, MAT_SILVER);
        }
    } else if (style == HERO_PALADIN_PLATE) {
        mesh.addSphere(X({-0.29f, 1.38f, 0.0f}), 0.155f, 14, 12, MAT_SILVER, {1.05f, 0.85f, 1.15f});
        mesh.addSphere(X({ 0.29f, 1.38f, 0.0f}), 0.155f, 14, 12, MAT_SILVER, {1.05f, 0.85f, 1.15f});
        mesh.addSphere(X({0.0f, hy, 0.0f}), 0.128f, 16, 14, MAT_SILVER, {0.92f, 1.14f, 1.06f});
        mesh.addBeveledBox(X({0.0f, hy + 0.01f, 0.12f}), {0.075f, 0.016f, 0.025f}, MAT_SHADOW_VOID, 0.003f, yaw);
        mesh.addBeveledBox(X({0.0f, hy + 0.13f, -0.02f}), {0.022f, 0.085f, 0.16f}, MAT_GOLD, 0.008f, yaw);
        mesh.addBeveledBox(X({-0.40f, 1.05f, 0.26f}), {0.04f, 0.46f, 0.30f}, MAT_SILVER, 0.015f, yaw + 0.35f);
        mesh.addBeveledBox(X({-0.43f, 1.08f, 0.28f}), {0.048f, 0.30f, 0.045f}, MAT_GOLD, 0.008f, yaw + 0.35f);
        mesh.addBeveledBox(X({-0.43f, 1.15f, 0.28f}), {0.048f, 0.045f, 0.20f}, MAT_GOLD, 0.008f, yaw + 0.35f);
        float swing = -0.35f + 0.65f * animPhase;
        float3 hand = X({0.36f, 1.56f, 0.26f});
        addCurvedRib(mesh, X({0.29f, 1.36f, 0.02f}), X({0.39f, 1.46f, 0.14f}), hand, hand + float3(0,0.02f,0), 0.056f, 0.044f, 6, 8, MAT_SILVER, 1.0f);
        float3 swDir = normalize(rotY(rotX({0.08f, 0.85f, 0.52f}, swing), yaw));
        float3 swSide = normalize(cross(swDir, float3(0,0,1)));
        addCurvedRib(mesh, hand - swSide*0.20f, hand - swSide*0.06f, hand + swSide*0.06f, hand + swSide*0.20f, 0.024f, 0.024f, 5, 6, MAT_GOLD, 1.0f);
        addCurvedRib(mesh, hand + swDir*0.04f, hand + swDir*0.48f, hand + swDir*0.98f, hand + swDir*1.36f,
                     0.048f, 0.006f, 8, 6, MAT_HOLY_LIGHT, 0.32f);
    } else if (style == HERO_CAVALIER_PLUMED) {
        std::vector<float2> col = {{0.16f, 1.42f}, {0.15f, 1.52f}, {0.16f, 1.56f}};
        mesh.addLathe(base, col, 20, MAT_CLOAK_DARK, 0, 0, yaw);
        mesh.addSphere(X({0.0f, hy - 0.01f, 0.0f}), 0.104f, 14, 12, MAT_SHADOW_VOID, {0.88f, 1.08f, 0.96f});
        std::vector<float2> brim = {
            {0.31f, 0.03f}, {0.29f, 0.055f}, {0.125f, 0.075f}, {0.118f, 0.19f}, {0.095f, 0.21f}, {0.001f, 0.215f}
        };
        mesh.addLathe(X({0.0f, hy + 0.02f, 0.0f}), brim, 26, MAT_CLOAK_DARK, -0.08f, 0.10f, yaw);
        std::vector<float2> hband = {{0.128f, 0.078f}, {0.125f, 0.112f}};
        mesh.addLathe(X({0.0f, hy + 0.02f, 0.0f}), hband, 22, MAT_VELVET, -0.08f, 0.10f, yaw);
        addCurvedRib(mesh, X({-0.11f, hy+0.11f, 0.02f}), X({-0.24f, hy+0.25f, -0.08f}),
                     X({-0.31f, hy+0.28f, -0.22f}), X({-0.28f, hy+0.19f, -0.36f}), 0.030f, 0.006f, 10, 7, MAT_VELVET, 0.42f);
        float3 hilt = X({0.26f, 1.02f, 0.24f});
        mesh.addSphere(hilt, 0.052f, 10, 8, MAT_SILVER);
        addCurvedRib(mesh, hilt, X({0.22f, 1.05f, 0.56f}), X({0.18f, 1.08f, 0.88f}), X({0.14f, 1.10f, 1.18f}),
                     0.015f, 0.003f, 8, 6, MAT_SILVER, 0.5f);
    }
}

inline void addHellHound(MeshBuilder& mesh, float3 base, float yaw, float scale, float stride, float leapY = 0.0f, bool frozen = false) {
    uint32_t bodyMat = frozen ? MAT_ICE_CRYSTAL : MAT_HOUND_HIDE;
    uint32_t eyeMat  = frozen ? MAT_GHOST_GLOW  : MAT_FLAME;
    auto X = [&](float3 p) { return rotY(p * scale, yaw) + base + float3(0, leapY, 0); };

    addCurvedRib(mesh, X({0, 0.56f, -0.58f}), X({0, 0.66f, -0.18f}), X({0, 0.72f, 0.24f}), X({0, 0.84f, 0.62f}),
                 0.16f*scale, 0.22f*scale, 10, 10, bodyMat, 1.15f);
    for (int s = 0; s < 6; s++) {
        float fs = float(s) / 5.0f;
        float3 sp = X({0, 0.78f + 0.14f*fs, -0.45f + fs*0.95f});
        addCurvedRib(mesh, sp, sp + rotY({0,0.12f*scale,-0.06f*scale}, yaw), sp + rotY({0,0.22f*scale,-0.14f*scale}, yaw),
                     sp + rotY({0,0.26f*scale,-0.18f*scale}, yaw), 0.032f*scale, 0.004f*scale, 4, 5, frozen ? MAT_ICE_CRYSTAL : MAT_BONE);
    }
    float3 hd = X({0, 0.90f, 0.76f});
    mesh.addSphere(hd, 0.18f*scale, 12, 10, bodyMat, {0.88f, 0.85f, 1.35f});
    addCurvedRib(mesh, hd, X({0, 0.92f, 0.96f}), X({0, 0.88f, 1.12f}), X({0, 0.85f, 1.18f}), 0.11f*scale, 0.055f*scale, 5, 7, bodyMat, 0.8f);
    addCurvedRib(mesh, X({0, 0.80f, 0.78f}), X({0, 0.72f, 0.96f}), X({0, 0.66f, 1.10f}), X({0, 0.65f, 1.14f}), 0.085f*scale, 0.038f*scale, 5, 7, bodyMat, 0.7f);
    mesh.addSphere(X({0, 0.78f, 0.95f}), 0.065f*scale, 8, 6, eyeMat);
    for (float sgn : {-1.0f, 1.0f}) {
        mesh.addSphere(X({sgn*0.095f, 0.96f, 0.88f}), 0.028f*scale, 6, 5, eyeMat);
        addCurvedRib(mesh, X({sgn*0.10f, 1.00f, 0.72f}), X({sgn*0.22f, 1.14f, 0.56f}),
                     X({sgn*0.28f, 1.24f, 0.34f}), X({sgn*0.24f, 1.32f, 0.18f}), 0.036f*scale, 0.005f*scale, 6, 6, frozen ? MAT_ICE_CRYSTAL : MAT_BONE);
        mesh.addBeveledBox(X({sgn*0.048f, 0.82f, 1.10f}), {0.012f*scale, 0.045f*scale, 0.012f*scale}, MAT_BONE, 0.003f, yaw);
        float fSwing = 0.24f * std::sin(stride + (sgn > 0 ? 0.0f : 3.14f));
        float bSwing = 0.24f * std::sin(stride + (sgn > 0 ? 2.4f : 5.54f));
        addCurvedRib(mesh, X({sgn*0.18f, 0.66f, 0.42f}), X({sgn*0.21f, 0.38f, 0.46f + fSwing*0.5f}),
                     X({sgn*0.19f, 0.14f, 0.38f + fSwing}), X({sgn*0.18f, 0.02f, 0.46f + fSwing}), 0.072f*scale, 0.038f*scale, 6, 7, bodyMat, 1.0f);
        addCurvedRib(mesh, X({sgn*0.17f, 0.56f, -0.46f}), X({sgn*0.20f, 0.36f, -0.62f + bSwing*0.5f}),
                     X({sgn*0.18f, 0.16f, -0.48f + bSwing}), X({sgn*0.17f, 0.02f, -0.40f + bSwing}), 0.078f*scale, 0.038f*scale, 6, 7, bodyMat, 1.0f);
    }
    float tw = 0.22f * std::sin(stride * 1.4f);
    addCurvedRib(mesh, X({0, 0.58f, -0.58f}), X({tw*0.5f, 0.68f, -0.88f}), X({tw, 0.85f, -1.12f}), X({tw*1.4f, 0.78f, -1.32f}),
                 0.045f*scale, 0.008f*scale, 7, 6, bodyMat, 1.0f);
}

inline void addDragon(MeshBuilder& mesh, float3 dc, float scale, float wingSpan, float flap, uint32_t bodyMat = MAT_UMBRAL_DRAGON, uint32_t eyeMat = MAT_GHOST_GLOW) {
    if (scale <= 0.02f) return;
    addCurvedRib(mesh, dc + float3(0,-0.85f,-0.85f), dc + float3(0,-0.45f,-0.45f), dc + float3(0,0.05f,-0.15f), dc + float3(0,0.45f,0.05f),
                 0.18f*scale, 0.30f*scale, 8, 10, bodyMat, 1.0f);
    addCurvedRib(mesh, dc + float3(0,0.42f,0.02f), dc + float3(0,0.88f,-0.15f), dc + float3(0,1.25f,0.32f), dc + float3(0,1.18f,0.82f),
                 0.22f*scale, 0.14f*scale, 12, 10, bodyMat, 1.0f);
    float3 head = dc + float3(0, 1.18f, 0.90f);
    mesh.addSphere(head, 0.24f*scale, 14, 12, bodyMat, {0.82f, 0.72f, 1.48f});
    addCurvedRib(mesh, head, head + float3(0,-0.02f,0.28f*scale), head + float3(0,-0.06f,0.52f*scale), head + float3(0,-0.09f,0.62f*scale),
                 0.14f*scale, 0.065f*scale, 6, 8, bodyMat, 0.75f);
    addCurvedRib(mesh, head + float3(0,-0.12f,0.06f*scale), head + float3(0,-0.22f,0.26f*scale), head + float3(0,-0.28f,0.44f*scale), head + float3(0,-0.29f,0.52f*scale),
                 0.10f*scale, 0.042f*scale, 6, 7, bodyMat, 0.65f);
    mesh.addSphere(head + float3(0,-0.12f,0.28f*scale), 0.075f*scale, 8, 6, eyeMat);
    for (float sgn : {-1.0f, 1.0f}) {
        mesh.addSphere(head + float3(sgn*0.13f*scale, 0.06f*scale, 0.22f*scale), 0.036f*scale, 8, 6, eyeMat);
        addCurvedRib(mesh, head + float3(sgn*0.12f*scale, 0.12f*scale, -0.05f), head + float3(sgn*0.42f*scale, 0.42f*scale, -0.35f),
                     head + float3(sgn*0.66f*scale, 0.65f*scale, -0.72f), head + float3(sgn*0.74f*scale, 0.85f*scale, -1.02f),
                     0.062f*scale, 0.008f, 8, 7, bodyMat, 1.0f);
        float3 sh    = dc + float3(sgn*0.26f, 0.38f, -0.10f);
        float3 elbow = dc + float3(sgn*wingSpan*0.44f, 1.38f + flap, -0.22f);
        float3 wrist = dc + float3(sgn*wingSpan*0.74f, 1.56f + flap*1.3f, 0.02f);
        float3 tip0  = dc + float3(sgn*wingSpan*1.06f, 1.35f + flap*1.6f, 0.22f);
        addCurvedRib(mesh, sh, lerp(sh,elbow,0.5f)+float3(0,0.18f,0), elbow, wrist, 0.078f*scale, 0.042f*scale, 8, 7, bodyMat, 1.0f);
        addCurvedRib(mesh, wrist, lerp(wrist,tip0,0.5f)+float3(0,0.10f,0), lerp(wrist,tip0,0.8f), tip0, 0.042f*scale, 0.010f*scale, 6, 6, bodyMat, 1.0f);
        float3 fTips[5] = {
            tip0,
            dc + float3(sgn*wingSpan*0.92f,  0.55f + flap*1.1f,  0.08f),
            dc + float3(sgn*wingSpan*0.72f,  0.05f + flap*0.7f, -0.10f),
            dc + float3(sgn*wingSpan*0.48f, -0.22f + flap*0.4f, -0.24f),
            dc + float3(sgn*0.24f,          -0.36f,             -0.36f)
        };
        for (int f = 1; f <= 3; f++) {
            addCurvedRib(mesh, wrist, lerp(wrist, fTips[f], 0.45f) + float3(0, 0.16f, -0.04f),
                         lerp(wrist, fTips[f], 0.80f), fTips[f], 0.032f*scale, 0.006f, 6, 6, bodyMat, 1.0f);
        }
        for (int f = 0; f < 4; f++) {
            float3 root = (f < 3) ? wrist : sh;
            float3 midScallop = lerp(fTips[f], fTips[f+1], 0.5f) + float3(-sgn*0.06f, 0.16f, -0.04f);
            mesh.addQuad(root, fTips[f], midScallop, fTips[f+1], bodyMat);
        }
        mesh.addQuad(sh, elbow, wrist, fTips[3], bodyMat);
    }
}
