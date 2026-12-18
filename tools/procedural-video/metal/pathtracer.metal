#include <metal_stdlib>
#include <metal_raytracing>
using namespace metal;
using namespace metal::raytracing;

struct Vertex {
    float px, py, pz, u;
    float nx, ny, nz, v;
};

struct Light {
    float4 posRad;    // xyz = pos, w = radius
    float4 colInt;    // xyz = color, w = intensity
    float4 dirSpot;   // xyz = dir, w = spotCos (<= -1 omni)
};

struct FrameParams {
    uint width;
    uint height;
    uint spp;
    uint frameIndex;
    float time;
    float aperture;
    float focusDist;
    float fovY;
    float4 camPosGhost;   // xyz = camPos, w = ghostPulse / special FX intensity
    float4 camFwdExp;     // xyz = camFwd, w = exposure
    float4 camRightCnt;   // xyz = camRight, w = as_type<float>(lightCount)
    float4 camUpFog;      // xyz = camUp, w = fogDensity
    float4 fogTintMood;   // xyz = ambient fog mist tint, w = mood (0=cool moon, 1=hellfire, 2=candlelight, 3=umbral, 4=dawn)
    float4 mistCenterRad; // xyz = localized mist center, w = mist intensity
};

// ---------------- RNG (PCG) ----------------
inline uint pcg_hash(uint v) {
    uint state = v * 747796405u + 2891336453u;
    uint word = ((state >> ((state >> 28u) + 4u)) ^ state) * 277803737u;
    return (word >> 22u) ^ word;
}
inline float rand01(thread uint& seed) {
    seed = pcg_hash(seed);
    return float(seed & 0x00FFFFFFu) * (1.0f / 16777216.0f);
}

// ---------------- 3D Value Noise & fBm ----------------
inline float hash3f(float3 p) {
    p = fract(p * 0.1031f);
    p += dot(p, p.yzx + 33.33f);
    return fract((p.x + p.y) * p.z);
}
inline float vnoise3(float3 x) {
    float3 i = floor(x);
    float3 f = fract(x);
    f = f * f * (3.0f - 2.0f * f);
    float n000 = hash3f(i + float3(0,0,0)), n100 = hash3f(i + float3(1,0,0));
    float n010 = hash3f(i + float3(0,1,0)), n110 = hash3f(i + float3(1,1,0));
    float n001 = hash3f(i + float3(0,0,1)), n101 = hash3f(i + float3(1,0,1));
    float n011 = hash3f(i + float3(0,1,1)), n111 = hash3f(i + float3(1,1,1));
    return mix(mix(mix(n000, n100, f.x), mix(n010, n110, f.x), f.y),
               mix(mix(n001, n101, f.x), mix(n011, n111, f.x), f.y), f.z);
}
inline float fbm3(float3 p, int oct) {
    float v = 0.0f, a = 0.5f;
    for (int i = 0; i < oct; i++) {
        v += a * vnoise3(p);
        p = p * 2.04f + float3(13.1f, 7.7f, 5.3f);
        a *= 0.5f;
    }
    return v;
}

inline void buildONB(float3 n, thread float3& t, thread float3& b) {
    float3 up = fabs(n.y) < 0.99f ? float3(0, 1, 0) : float3(1, 0, 0);
    t = normalize(cross(up, n));
    b = cross(n, t);
}

// ---------------- Procedural Heraldic Scarwall Banner ----------------
inline float3 sampleBanner(float2 uv, thread float& rough, thread float& metal) {
    float weave = 0.90f + 0.10f * sin(uv.x * 320.0f) * sin(uv.y * 420.0f);
    float grime = fbm3(float3(uv * 5.5f, 1.7f), 3);
    float stain = smoothstep(0.32f, 0.72f, fbm3(float3(uv * 2.8f, 9.1f), 3));
    float3 crimson = mix(float3(0.06f, 0.008f, 0.010f), float3(0.24f, 0.018f, 0.022f), grime * (1.0f - 0.5f * stain)) * weave;
    float edgeDark = smoothstep(0.0f, 0.12f, uv.x) * smoothstep(1.0f, 0.88f, uv.x) * smoothstep(0.02f, 0.28f, uv.y);
    crimson *= mix(0.28f, 1.0f, edgeDark);
    rough = mix(0.92f, 0.74f, grime);
    metal = 0.0f;

    float bx = min(uv.x, 1.0f - uv.x);
    bool border = (bx > 0.055f && bx < 0.080f && uv.y > 0.14f && uv.y < 0.96f);
    float2 p = float2((uv.x - 0.5f) * 1.15f, (uv.y - 0.66f) * 1.45f);
    float ax = fabs(p.x);
    float wing = 0.0f;
    if (ax > 0.045f && ax < 0.44f) {
        float wyTop = 0.16f + 0.16f * sin(ax * 5.0f) - 0.24f * ax;
        float wyBot = -0.05f - 0.14f * ax + 0.045f * sin(ax * 48.0f);
        if (p.y < wyTop && p.y > wyBot) wing = 1.0f;
    }
    float body = (length(float2(ax * 2.2f, (p.y - 0.02f) * 1.15f)) < 0.20f) ? 1.0f : 0.0f;
    float head = (length(float2((p.x - 0.01f) * 1.6f, (p.y - 0.23f) * 1.4f)) < 0.10f) ? 1.0f : 0.0f;
    float crown = (ax < 0.09f && p.y > 0.29f && p.y < 0.36f + 0.028f * cos(ax * 95.0f)) ? 1.0f : 0.0f;
    float tail = (ax < 0.10f && p.y < -0.14f && p.y > -0.30f + 0.025f * sin(ax * 65.0f)) ? 1.0f : 0.0f;
    float emblem = clamp(wing + body + head + crown + tail, 0.0f, 1.0f);
    float flake = smoothstep(0.24f, 0.52f, fbm3(float3(uv * 18.0f, 4.2f), 3));
    if (border || emblem > 0.5f) {
        float3 goldInk = float3(0.55f, 0.40f, 0.15f) * (0.65f + 0.45f * grime);
        crimson = mix(crimson, goldInk, (border ? 0.72f : 0.88f) * flake);
        rough = mix(rough, 0.36f, flake * 0.75f);
        metal = mix(metal, 0.72f, flake * 0.75f);
    }
    return crimson;
}

// ---------------- Material Evaluation (25 Procedural PBR Materials) ----------------
struct SurfMat {
    float3 albedo;
    float roughness;
    float metallic;
    float3 emission;
    float3 normal;
};

inline SurfMat evalMaterial(uint matId, float3 p, float3 N, float2 uv, float time, float fxPulse) {
    SurfMat m;
    m.albedo = float3(0.5f);
    m.roughness = 0.6f;
    m.metallic = 0.0f;
    m.emission = float3(0.0f);
    m.normal = N;

    float3 T, B;
    buildONB(N, T, B);

    if (matId == 0u) { // MAT_STONE_FLOOR: wet/dry gothic flagstones with mirror puddles!
        float nMacro = fbm3(float3(p.x * 0.62f + 1.3f, 0.2f, p.z * 0.62f - 0.7f), 3);
        float nMed   = fbm3(p * 4.8f, 3);
        float nFine  = fbm3(p * 24.0f, 2);
        float nCrack = fabs(fbm3(p * 8.5f, 2) - 0.5f);
        float crackMask = smoothstep(0.015f, 0.055f, nCrack);
        float fgBoost = 0.14f * exp(-((p.z - 2.0f)*(p.z - 2.0f)) / 2.6f);
        float puddleMask = smoothstep(0.46f, 0.56f, nMacro + fgBoost) * smoothstep(0.80f, 0.96f, N.y);
        float3 dryStone = mix(float3(0.055f, 0.060f, 0.072f), float3(0.155f, 0.148f, 0.142f), nMed * 0.65f + nFine * 0.35f) * mix(0.40f, 1.0f, crackMask);
        m.albedo = mix(dryStone, dryStone * 0.26f, puddleMask);
        m.roughness = mix(mix(0.42f, 0.78f, nMed), 0.016f, puddleMask);
        float bumpAmp = mix(0.28f, 0.003f, puddleMask);
        float gx = fbm3((p + T * 0.015f) * 14.0f, 2) - fbm3((p - T * 0.015f) * 14.0f, 2);
        float gz = fbm3((p + B * 0.015f) * 14.0f, 2) - fbm3((p - B * 0.015f) * 14.0f, 2);
        m.normal = normalize(N - (T * gx + B * gz) * bumpAmp * 4.5f);
    } else if (matId == 1u) { // MAT_STONE_WALL: Damp dark Gothic ashlar masonry
        float n1 = fbm3(p * 2.4f, 3);
        float n2 = fbm3(p * 14.0f, 2);
        float row = floor(p.y * 2.5f);
        float stagger = fract(row * 0.5f) * 0.5f;
        float bx = fract((p.x + p.z) * 1.25f + stagger);
        float by = fract(p.y * 2.5f);
        float mortar = (smoothstep(0.0f, 0.045f, bx) * smoothstep(1.0f, 0.955f, bx) *
                        smoothstep(0.0f, 0.065f, by) * smoothstep(1.0f, 0.935f, by));
        float blockTint = hash3f(float3(floor((p.x + p.z) * 1.25f + stagger), row, 3.0f));
        float3 ashlar = mix(float3(0.045f, 0.050f, 0.062f), float3(0.135f, 0.130f, 0.125f), blockTint * 0.55f + n1 * 0.45f);
        ashlar *= mix(0.32f, 1.0f, mortar) * (0.82f + 0.36f * n2) * mix(0.50f, 1.0f, smoothstep(0.0f, 1.6f, p.y));
        m.albedo = ashlar;
        m.roughness = mix(0.86f, 0.48f, n1 * smoothstep(0.0f, 1.4f, p.y));
        float gx = fbm3((p + T * 0.02f) * 10.0f, 2) - fbm3((p - T * 0.02f) * 10.0f, 2);
        float gy = fbm3((p + B * 0.02f) * 10.0f, 2) - fbm3((p - B * 0.02f) * 10.0f, 2);
        m.normal = normalize(N - (T * gx + B * gy) * 0.52f);
    } else if (matId == 2u) { // MAT_BONE
        float stria = fbm3(float3(p.x * 22.0f, p.y * 5.0f, p.z * 22.0f), 3);
        float age   = fbm3(p * 4.5f, 3);
        float grime = smoothstep(0.30f, 0.72f, fbm3(p * 11.0f + float3(2.1f), 2));
        float3 ivory = mix(float3(0.24f, 0.20f, 0.16f), float3(0.56f, 0.50f, 0.41f), age * 0.6f + stria * 0.4f) * mix(0.68f, 1.05f, grime);
        ivory = mix(ivory, ivory * float3(0.84f, 0.88f, 0.96f), smoothstep(0.45f, 0.95f, N.y) * 0.30f);
        m.albedo = ivory;
        m.roughness = mix(0.26f, 0.62f, stria);
        float gx = fbm3((p + T * 0.008f) * 18.0f, 2) - fbm3((p - T * 0.008f) * 18.0f, 2);
        float gy = fbm3((p + B * 0.008f) * 18.0f, 2) - fbm3((p - B * 0.008f) * 18.0f, 2);
        m.normal = normalize(N - (T * gx + B * gy) * 0.34f);
    } else if (matId == 3u) { // MAT_VELVET: Deep royal blood-crimson tufted velvet
        float n = fbm3(p * 24.0f, 2);
        float tu = sin((p.x + p.z) * 28.0f) * sin((p.x - p.z) * 28.0f);
        m.albedo = float3(0.16f, 0.010f, 0.016f) * (0.78f + 0.22f * smoothstep(-0.6f, 0.4f, tu)) * (0.85f + 0.3f * n);
        m.roughness = 0.88f;
    } else if (matId == 4u) { // MAT_BANNER
        float rough = 0.84f, met = 0.0f;
        m.albedo = sampleBanner(uv, rough, met);
        m.roughness = rough;
        m.metallic = met;
    } else if (matId == 5u) { // MAT_SILVER
        float patina = fbm3(p * 28.0f, 2);
        m.albedo = mix(float3(0.72f, 0.75f, 0.80f), float3(0.97f, 0.97f, 0.99f), patina);
        m.metallic = 0.98f;
        m.roughness = mix(0.05f, 0.20f, patina);
    } else if (matId == 6u) { // MAT_GOLD
        float patina = fbm3(p * 24.0f, 2);
        m.albedo = mix(float3(0.76f, 0.56f, 0.18f), float3(0.98f, 0.82f, 0.34f), patina);
        m.metallic = 0.98f;
        m.roughness = mix(0.07f, 0.22f, patina);
    } else if (matId == 7u) { // MAT_IRON
        float rust = fbm3(p * 14.0f, 3);
        m.albedo = mix(float3(0.06f, 0.065f, 0.075f), float3(0.18f, 0.09f, 0.055f), smoothstep(0.58f, 0.88f, rust));
        m.metallic = mix(0.90f, 0.45f, smoothstep(0.58f, 0.88f, rust));
        m.roughness = mix(0.28f, 0.58f, rust);
    } else if (matId == 8u) { // MAT_WOOD
        float grain = fbm3(float3(p.x * 5.0f, p.y * 26.0f, p.z * 26.0f), 3);
        m.albedo = mix(float3(0.045f, 0.028f, 0.018f), float3(0.15f, 0.090f, 0.052f), grain);
        m.roughness = mix(0.42f, 0.72f, grain);
    } else if (matId == 9u) { // MAT_FLAME
        float fl = 0.85f + 0.30f * sin(time * 13.7f + p.x * 9.0f + p.y * 6.0f);
        float core = clamp(1.0f - uv.y * 1.15f, 0.0f, 1.0f);
        m.albedo = float3(0.0f);
        m.emission = mix(float3(1.0f, 0.22f, 0.03f), float3(1.0f, 0.82f, 0.36f), core * core) * 18.0f * fl;
    } else if (matId == 10u) { // MAT_GLASS_MOON
        float cloud = fbm3(float3(p.y * 0.45f + time * 0.03f, p.z * 0.35f, 1.2f), 3);
        m.albedo = float3(0.0f);
        m.emission = mix(float3(0.28f, 0.50f, 0.96f), float3(0.76f, 0.90f, 1.0f), cloud) * 9.5f;
    } else if (matId == 11u) { // MAT_EMBER
        m.albedo = float3(0.0f);
        m.emission = float3(1.0f, 0.26f, 0.03f) * 18.0f;
    } else if (matId == 12u) { // MAT_GHOST_GLOW
        m.albedo = float3(0.0f);
        m.emission = float3(0.32f, 0.85f, 1.0f) * (1.2f + 9.5f * fxPulse);
    } else if (matId == 13u) { // MAT_SHADOW_VOID
        m.albedo = float3(0.008f, 0.007f, 0.008f);
        m.roughness = 0.98f;
    } else if (matId == 14u) { // MAT_ASH_FLOOR: Charred blackened stone + glowing red-orange ember fissures!
        float nAsh = fbm3(p * 3.8f, 3);
        float crk = fabs(fbm3(p * 4.5f + float3(0.7f, 0.0f, 1.9f), 3) - 0.5f);
        float glow = smoothstep(0.048f, 0.008f, crk) * smoothstep(0.35f, 0.72f, nAsh);
        float pulse = 0.75f + 0.25f * sin(time * 4.2f + p.x * 2.5f + p.z * 2.1f);
        m.albedo = mix(float3(0.03f, 0.028f, 0.030f), float3(0.11f, 0.105f, 0.10f), nAsh);
        m.roughness = mix(0.88f, 0.55f, nAsh);
        m.emission = float3(1.0f, 0.24f, 0.03f) * glow * 5.2f * pulse;
    } else if (matId == 15u) { // MAT_HOUND_HIDE: Charred obsidian-black hell-hound hide with volcanic magma cracks!
        float n = fbm3(p * 11.0f, 3);
        float vein = smoothstep(0.055f, 0.010f, fabs(n - 0.5f));
        float pulse = 0.8f + 0.35f * sin(time * 8.0f + p.y * 5.0f);
        m.albedo = mix(float3(0.022f, 0.018f, 0.020f), float3(0.08f, 0.045f, 0.035f), n);
        m.roughness = mix(0.35f, 0.72f, n);
        m.emission = float3(1.0f, 0.28f, 0.03f) * vein * 7.5f * pulse;
    } else if (matId == 16u) { // MAT_HOLY_LIGHT: Radiant cathedral-gold holy blade & burst!
        float fl = 0.90f + 0.16f * sin(time * 16.0f + p.y * 12.0f);
        m.albedo = float3(1.0f, 0.88f, 0.45f);
        m.metallic = 0.85f;
        m.roughness = 0.12f;
        m.emission = float3(1.0f, 0.78f, 0.28f) * (5.5f + 6.5f * fxPulse) * fl;
    } else if (matId == 17u) { // MAT_ICE_CRYSTAL: Deep jewel-like glacial dragon-frost crystal!
        float facet = fbm3(p * 14.0f, 3);
        float edge = smoothstep(0.55f, 0.86f, facet);
        m.albedo = mix(float3(0.08f, 0.42f, 0.82f), float3(0.58f, 0.90f, 1.0f), facet);
        m.metallic = 0.28f;
        m.roughness = mix(0.025f, 0.12f, facet);
        m.emission = float3(0.10f, 0.50f, 0.95f) * (0.14f + 0.55f * edge);
        float gx = fbm3((p + T * 0.015f) * 18.0f, 2) - fbm3((p - T * 0.015f) * 18.0f, 2);
        float gy = fbm3((p + B * 0.015f) * 18.0f, 2) - fbm3((p - B * 0.015f) * 18.0f, 2);
        m.normal = normalize(N - (T * gx + B * gy) * 0.55f);
    } else if (matId == 18u) { // MAT_CRYSTAL_GLASS: Gleaming crystal goblet / decanter
        m.albedo = float3(0.88f, 0.92f, 0.96f);
        m.metallic = 0.78f;
        m.roughness = 0.03f;
    } else if (matId == 19u) { // MAT_BLOOD_LIQUID: Deep glossy ruby-crimson blood/wine in goblet!
        m.albedo = float3(0.38f, 0.012f, 0.022f);
        m.metallic = 0.15f;
        m.roughness = 0.02f;
        m.emission = float3(0.18f, 0.008f, 0.014f);
    } else if (matId == 20u) { // MAT_WAX_CANDLE: Creamy warm ivory beeswax
        float n = fbm3(p * 18.0f, 2);
        m.albedo = mix(float3(0.68f, 0.60f, 0.46f), float3(0.88f, 0.80f, 0.66f), n);
        m.roughness = 0.42f;
        // Subtle subsurface candle-top glow
        m.emission = float3(0.35f, 0.16f, 0.04f) * smoothstep(0.65f, 0.98f, uv.y) * 0.8f;
    } else if (matId == 21u) { // MAT_CLOAK_DARK: Deep dark charcoal-indigo woven wool/leather cloak
        float n = fbm3(p * 16.0f, 3);
        float weave = 0.92f + 0.08f * sin(p.x * 160.0f) * sin(p.y * 160.0f);
        m.albedo = mix(float3(0.014f, 0.015f, 0.022f), float3(0.044f, 0.040f, 0.052f), n) * weave;
        m.roughness = mix(0.76f, 0.92f, n);
        float gx = fbm3((p + T * 0.012f) * 24.0f, 2) - fbm3((p - T * 0.012f) * 24.0f, 2);
        float gy = fbm3((p + B * 0.012f) * 24.0f, 2) - fbm3((p - B * 0.012f) * 24.0f, 2);
        m.normal = normalize(N - (T * gx + B * gy) * 0.35f);
    } else if (matId == 22u) { // MAT_UMBRAL_DRAGON: Pitch obsidian shadow-scales with crisp amethyst-cyan rune veins!
        float sc = fbm3(p * 12.0f, 3);
        float vein = smoothstep(0.65f, 0.80f, sc);
        m.albedo = mix(float3(0.010f, 0.008f, 0.022f), float3(0.045f, 0.020f, 0.095f), sc);
        m.metallic = 0.58f;
        m.roughness = mix(0.16f, 0.42f, sc);
        m.emission = mix(float3(0.45f, 0.14f, 0.92f), float3(0.18f, 0.82f, 1.0f), vein) * (0.45f + 0.95f * fxPulse) * vein;
    } else if (matId == 23u) { // MAT_DAWN_SKY: Warm golden-rose sunrise sky outside gothic window!
        float y = clamp((p.y - 0.8f) / 4.2f, 0.0f, 1.0f);
        float cloud = fbm3(float3(p.y * 0.55f, p.z * 0.4f + time * 0.04f, 3.1f), 3);
        float3 horizon = float3(1.00f, 0.66f, 0.34f);
        float3 zenith  = float3(0.55f, 0.68f, 0.92f);
        m.albedo = float3(0.0f);
        m.emission = mix(horizon, zenith, y) * mix(0.8f, 1.35f, cloud) * 9.0f;
    } else if (matId == 24u) { // MAT_MIRROR_GOLD: Antique silvered mirror glass
        float tarnish = fbm3(p * 6.0f, 2);
        m.albedo = mix(float3(0.75f, 0.76f, 0.72f), float3(0.95f, 0.94f, 0.90f), tarnish);
        m.metallic = 0.99f;
        m.roughness = mix(0.02f, 0.12f, 1.0f - tarnish);
    }
    return m;
}

// ---------------- GGX Microfacet PBR ----------------
inline float D_GGX(float NoH, float a) {
    float a2 = a * a;
    float d = NoH * NoH * (a2 - 1.0f) + 1.0f;
    return a2 / (3.14159265f * d * d + 1e-7f);
}
inline float G_Smith(float NoV, float NoL, float rough) {
    float k = (rough + 1.0f); k = (k * k) * 0.125f;
    float gv = NoV / (NoV * (1.0f - k) + k + 1e-6f);
    float gl = NoL / (NoL * (1.0f - k) + k + 1e-6f);
    return gv * gl;
}
inline float3 F_Schlick(float cosT, float3 F0) {
    return F0 + (1.0f - F0) * pow(clamp(1.0f - cosT, 0.0f, 1.0f), 5.0f);
}
inline float3 evalBRDF(float3 N, float3 V, float3 L, SurfMat mat) {
    float NoL = max(dot(N, L), 0.0f);
    float NoV = max(dot(N, V), 1e-4f);
    if (NoL <= 0.0f) return float3(0.0f);
    float3 H = normalize(V + L);
    float NoH = max(dot(N, H), 0.0f);
    float VoH = max(dot(V, H), 0.0f);
    float rough = clamp(mat.roughness, 0.015f, 0.99f);
    float a = rough * rough;
    float3 F0 = mix(float3(0.04f), mat.albedo, mat.metallic);
    float3 F = F_Schlick(VoH, F0);
    float D = D_GGX(NoH, a);
    float G = G_Smith(NoV, NoL, rough);
    float3 spec = (D * G * F) / (4.0f * NoV * NoL + 1e-5f);
    float3 kd = (1.0f - F) * (1.0f - mat.metallic);
    float3 diff = kd * mat.albedo * (1.0f / 3.14159265f);
    return (diff + spec) * NoL;
}

inline float3 sampleGGX(float3 N, float rough, float u1, float u2) {
    float a = max(0.016f, rough * rough);
    float phi = 6.2831853f * u1;
    float cosT = sqrt((1.0f - u2) / (1.0f + (a * a - 1.0f) * u2 + 1e-6f));
    float sinT = sqrt(max(0.0f, 1.0f - cosT * cosT));
    float3 T, B;
    buildONB(N, T, B);
    return normalize(T * (sinT * cos(phi)) + B * (sinT * sin(phi)) + N * cosT);
}

inline float3 sampleCosineHemi(float3 N, float u1, float u2) {
    float r = sqrt(u1);
    float phi = 6.2831853f * u2;
    float z = sqrt(max(0.0f, 1.0f - u1));
    float3 T, B;
    buildONB(N, T, B);
    return normalize(T * (r * cos(phi)) + B * (r * sin(phi)) + N * z);
}

inline float hgPhase(float cosTheta, float g) {
    float g2 = g * g;
    return (1.0f - g2) / (4.0f * 3.14159265f * pow(max(0.05f, 1.0f + g2 - 2.0f * g * cosTheta), 1.5f));
}

// ---------------- Kernel 1: Dual-BVH Hardware-Raytraced Monte Carlo Path Tracer ----------------
kernel void kernel_pathtrace(
    constant FrameParams& P [[buffer(0)]],
    device const Vertex* staticVerts [[buffer(1)]],
    device const uint* staticIdx [[buffer(2)]],
    device const uint* staticMat [[buffer(3)]],
    device const Vertex* dynVerts [[buffer(4)]],
    device const uint* dynIdx [[buffer(5)]],
    device const uint* dynMat [[buffer(6)]],
    device const Light* lights [[buffer(7)]],
    instance_acceleration_structure accel [[buffer(8)]],
    device float4* outColor [[buffer(9)]],
    device float4* outAlbedo [[buffer(10)]],
    device float4* outNormalDepth [[buffer(11)]],
    constant uint& rowOffset [[buffer(12)]],
    uint2 gid [[thread_position_in_grid]])
{
    uint px = gid.x;
    uint py = gid.y + rowOffset;
    if (px >= P.width || py >= P.height) return;
    uint pix = py * P.width + px;
    uint seed = pcg_hash(pix * 1973u + P.frameIndex * 9277u + 54321u);

    intersector<triangle_data, instancing> inter;
    inter.assume_geometry_type(geometry_type::triangle);
    inter.set_triangle_cull_mode(triangle_cull_mode::none);

    intersector<triangle_data, instancing> shadowInter;
    shadowInter.assume_geometry_type(geometry_type::triangle);
    shadowInter.accept_any_intersection(true);

    float aspect = float(P.width) / float(P.height);
    float tanHalfFov = tan(P.fovY * 0.5f);
    float3 camPos = P.camPosGhost.xyz;
    float fxPulse = P.camPosGhost.w;
    float3 camFwd = P.camFwdExp.xyz;
    float3 camRight = P.camRightCnt.xyz;
    uint lightCount = as_type<uint>(P.camRightCnt.w);
    float3 camUp = P.camUpFog.xyz;
    float fogDensity = P.camUpFog.w;
    float3 mistTint = P.fogTintMood.xyz;
    float3 mistCenter = P.mistCenterRad.xyz;
    float mistIntensity = P.mistCenterRad.w;

    float3 sumRad = float3(0.0f);
    float3 sumAlb = float3(0.0f);
    float3 sumNrm = float3(0.0f);
    float sumDepth = 0.0f;

    for (uint s = 0; s < P.spp; s++) {
        float jx = rand01(seed), jy = rand01(seed);
        float ndcX = ((float(px) + jx) / float(P.width)) * 2.0f - 1.0f;
        float ndcY = 1.0f - ((float(py) + jy) / float(P.height)) * 2.0f;

        float3 pinDir = normalize(camFwd + camRight * (ndcX * aspect * tanHalfFov) + camUp * (ndcY * tanHalfFov));
        float3 rayOrg = camPos;
        float3 rayDir = pinDir;
        if (P.aperture > 1e-5f) {
            float r = sqrt(rand01(seed)) * P.aperture;
            float ang = 6.2831853f * rand01(seed);
            float3 lensOff = camRight * (r * cos(ang)) + camUp * (r * sin(ang));
            float3 focusPt = camPos + pinDir * (P.focusDist / max(0.1f, dot(pinDir, camFwd)));
            rayOrg = camPos + lensOff;
            rayDir = normalize(focusPt - rayOrg);
        }

        float3 throughput = float3(1.0f);
        float3 rad = float3(0.0f);
        float firstHitT = 16.0f;

        for (int bounce = 0; bounce < 3; bounce++) {
            ray r;
            r.origin = rayOrg;
            r.direction = rayDir;
            r.min_distance = 0.0015f;
            r.max_distance = 35.0f;

            auto hit = inter.intersect(r, accel);
            if (hit.type == intersection_type::none) {
                float sy = clamp(rayDir.y * 0.5f + 0.5f, 0.0f, 1.0f);
                float3 sky = mix(float3(0.006f, 0.009f, 0.018f), float3(0.025f, 0.055f, 0.13f), sy);
                rad += throughput * sky;
                break;
            }

            uint triIdx = hit.primitive_id;
            bool isDyn = (hit.instance_id == 1u);
            device const Vertex* Vbuf = isDyn ? dynVerts : staticVerts;
            device const uint* Ibuf = isDyn ? dynIdx : staticIdx;
            device const uint* Mbuf = isDyn ? dynMat : staticMat;

            uint i0 = Ibuf[triIdx * 3u + 0u];
            uint i1 = Ibuf[triIdx * 3u + 1u];
            uint i2 = Ibuf[triIdx * 3u + 2u];
            Vertex v0 = Vbuf[i0], v1 = Vbuf[i1], v2 = Vbuf[i2];
            float2 bc = hit.triangle_barycentric_coord;
            float w0 = 1.0f - bc.x - bc.y;

            float3 hitPos = rayOrg + rayDir * hit.distance;
            float3 interpN = normalize(float3(v0.nx, v0.ny, v0.nz) * w0 +
                                       float3(v1.nx, v1.ny, v1.nz) * bc.x +
                                       float3(v2.nx, v2.ny, v2.nz) * bc.y);
            if (dot(interpN, -rayDir) < 0.0f) interpN = -interpN;
            float2 uv = float2(v0.u, v0.v) * w0 + float2(v1.u, v1.v) * bc.x + float2(v2.u, v2.v) * bc.y;

            uint mid = Mbuf[triIdx];
            SurfMat mat = evalMaterial(mid, hitPos, interpN, uv, P.time, fxPulse);

            if (bounce == 0) {
                firstHitT = hit.distance;
                sumAlb += (length(mat.emission) > 0.1f) ? clamp(mat.emission * 0.15f, 0.0f, 1.0f) : mat.albedo;
                sumNrm += mat.normal;
                sumDepth += hit.distance;
            }

            if (length(mat.emission) > 0.0f) {
                float3 em = (bounce == 0) ? mat.emission : min(mat.emission, float3(5.0f));
                rad += throughput * em;
                if (length(mat.albedo) < 0.01f) break;
            }

            float3 V = -rayDir;
            float3 N = mat.normal;

            // Stochastic 1-light NEE per bounce
            uint li = pcg_hash(seed + bounce * 97u) % max(1u, lightCount);
            float lightPdfInv = float(max(1u, lightCount));
            {
                Light L = lights[li];
                float3 Lpos = L.posRad.xyz; float Lrad = L.posRad.w;
                float3 Lcol = L.colInt.xyz; float Lint = L.colInt.w;
                float3 Ldir = L.dirSpot.xyz; float Lspot = L.dirSpot.w;

                float u1 = rand01(seed), u2 = rand01(seed);
                float z = 1.0f - 2.0f * u1;
                float rr = sqrt(max(0.0f, 1.0f - z * z));
                float phi = 6.2831853f * u2;
                float3 lpos = Lpos + float3(rr * cos(phi), z, rr * sin(phi)) * Lrad;

                float3 toL = lpos - hitPos;
                float dist2 = dot(toL, toL);
                float dist = sqrt(dist2);
                float3 ldir = toL / max(dist, 1e-5f);
                float NoL = dot(N, ldir);
                if (NoL > 0.0f) {
                    float spotAtten = 1.0f;
                    bool inCone = true;
                    if (Lspot > -0.95f) {
                        float cd = dot(-ldir, normalize(Ldir));
                        if (cd < Lspot) inCone = false;
                        else spotAtten = smoothstep(Lspot, min(0.995f, Lspot + 0.16f), cd);
                    }
                    if (inCone) {
                        ray sr;
                        sr.origin = hitPos + interpN * 0.004f;
                        sr.direction = ldir;
                        sr.min_distance = 0.002f;
                        sr.max_distance = max(0.01f, dist - Lrad - 0.02f);
                        auto sh = shadowInter.intersect(sr, accel);
                        if (sh.type == intersection_type::none) {
                            float3 brdf = evalBRDF(N, V, ldir, mat);
                            float atten = spotAtten * Lint / (dist2 + 0.30f);
                            float3 contrib = throughput * brdf * Lcol * (atten * lightPdfInv);
                            rad += min(contrib, float3(bounce == 0 ? 16.0f : 4.5f));
                        }
                    }
                }
            }

            float3 F0 = mix(float3(0.04f), mat.albedo, mat.metallic);
            float fres = clamp(F_Schlick(max(dot(N, V), 0.0f), F0).x, 0.05f, 0.95f);
            float specProb = clamp(mix(fres, 0.95f, mat.metallic), 0.08f, 0.96f);

            float3 nextDir;
            if (rand01(seed) < specProb) {
                float3 H = sampleGGX(N, mat.roughness, rand01(seed), rand01(seed));
                nextDir = reflect(-V, H);
                float NoL = dot(N, nextDir);
                if (NoL <= 0.0f) break;
                float NoV = max(dot(N, V), 1e-4f);
                float NoH = max(dot(N, H), 1e-4f);
                float VoH = max(dot(V, H), 1e-4f);
                float3 F = F_Schlick(VoH, F0);
                float G = G_Smith(NoV, NoL, clamp(mat.roughness, 0.015f, 0.99f));
                float3 w = (F * G * VoH) / max(NoV * NoH * specProb, 1e-4f);
                throughput *= min(w, float3(3.5f));
            } else {
                nextDir = sampleCosineHemi(N, rand01(seed), rand01(seed));
                float3 F = F_Schlick(max(dot(N, V), 0.0f), F0);
                float3 kd = (1.0f - F) * (1.0f - mat.metallic);
                throughput *= kd * mat.albedo / max(1.0f - specProb, 0.05f);
            }

            rayOrg = hitPos + interpN * 0.004f;
            rayDir = nextDir;
        }

        // -------- Single-Scatter Volumetric God-Rays (Light 0 hero shaft + localized atmosphere mist!) --------
        float maxVolT = min(firstHitT, 11.5f);
        const int VSTEPS = 3;
        float dt = maxVolT / float(VSTEPS);
        float jitter = rand01(seed);
        float3 volLight = float3(0.0f);
        float3 trans = float3(1.0f);
        Light Lhero = lights[0];
        float3 Mpos = Lhero.posRad.xyz; float Mrad = Lhero.posRad.w;
        float3 Mcol = Lhero.colInt.xyz; float Mint = Lhero.colInt.w;
        float3 Mdir = normalize(Lhero.dirSpot.xyz); float Mspot = Lhero.dirSpot.w;

        for (int vs = 0; vs < VSTEPS; vs++) {
            float t = (float(vs) + jitter) * dt;
            float3 pp = camPos + pinDir * t;
            float swirl = fbm3(pp * 0.55f + float3(P.time * 0.07f, -P.time * 0.04f, P.time * 0.03f), 2);
            float dens = fogDensity * (0.45f + 1.15f * swirl);

            float3 toM = Mpos - pp;
            float dist2 = dot(toM, toM);
            float dist = sqrt(dist2);
            float3 ldir = toM / max(dist, 1e-5f);
            bool inHero = (Mspot <= -0.95f) || (dot(-ldir, Mdir) > Mspot);
            if (inHero) {
                float spot = (Mspot <= -0.95f) ? 1.0f : smoothstep(Mspot, min(0.995f, Mspot + 0.12f), dot(-ldir, Mdir));
                ray sr;
                sr.origin = pp;
                sr.direction = ldir;
                sr.min_distance = 0.02f;
                sr.max_distance = max(0.05f, dist - Mrad - 0.05f);
                auto sh = shadowInter.intersect(sr, accel);
                if (sh.type == intersection_type::none) {
                    float phase = hgPhase(dot(pinDir, ldir), 0.68f);
                    float3 stepVol = trans * dens * Mcol * (Mint * spot * phase / (dist2 + 1.4f)) * (dt * 1.85f);
                    volLight += min(stepVol, float3(1.1f));
                }
            }
            // Localized atmospheric glow/mist (ghostly cyan, hellfire glow, arcane violet, or golden dawn!)
            if (mistIntensity > 0.001f) {
                float3 dp = pp - mistCenter;
                float nearM = exp(-dot(dp, dp) * 0.55f);
                volLight += min(trans * nearM * swirl * mistTint * mistIntensity * dt, float3(0.45f));
            }
            trans *= exp(-dens * dt * 0.20f);
        }
        rad = rad * trans + volLight;

        if (all(isfinite(rad))) {
            sumRad += min(rad, float3(20.0f));
        }
    }

    float invS = 1.0f / float(P.spp);
    outColor[pix] = float4(sumRad * invS, 1.0f);
    outAlbedo[pix] = float4(sumAlb * invS, 1.0f);
    float3 avgN = sumNrm * invS;
    float nl = length(avgN);
    outNormalDepth[pix] = float4(nl > 1e-4f ? avgN / nl : float3(0, 1, 0), sumDepth * invS);
}

// ---------------- Kernel 2: Edge-Avoiding À-Trous Wavelet AOV Denoiser ----------------
struct DenoiseParams {
    uint width;
    uint height;
    int stepSize;
    float sigmaColor;
    float sigmaNormal;
    float sigmaDepth;
};

kernel void kernel_atrous(
    constant DenoiseParams& D [[buffer(0)]],
    device const float4* inColor [[buffer(1)]],
    device const float4* albedo [[buffer(2)]],
    device const float4* normalDepth [[buffer(3)]],
    device float4* outColor [[buffer(4)]],
    uint2 gid [[thread_position_in_grid]])
{
    if (gid.x >= D.width || gid.y >= D.height) return;
    int x = int(gid.x), y = int(gid.y);
    uint idx = gid.y * D.width + gid.x;

    float3 c0 = inColor[idx].xyz;
    float3 a0 = albedo[idx].xyz;
    float4 nd0 = normalDepth[idx];
    float3 n0 = nd0.xyz;
    float z0 = nd0.w;

    const float kW[3] = { 1.0f, 0.6667f, 0.25f };
    float3 sum = c0;
    float wSum = 1.0f;

    for (int dy = -2; dy <= 2; dy++) {
        int ny = clamp(y + dy * D.stepSize, 0, int(D.height) - 1);
        for (int dx = -2; dx <= 2; dx++) {
            if (dx == 0 && dy == 0) continue;
            int nx = clamp(x + dx * D.stepSize, 0, int(D.width) - 1);
            uint nidx = uint(ny) * D.width + uint(nx);

            float3 c1 = inColor[nidx].xyz;
            float3 a1 = albedo[nidx].xyz;
            float4 nd1 = normalDepth[nidx];

            float3 dc = c0 - c1;
            float cDist = dot(dc, dc) / (D.sigmaColor * D.sigmaColor + 1e-4f);
            float3 da = a0 - a1;
            float aDist = dot(da, da) / (0.12f * 0.12f);
            float nDot = max(0.0f, dot(n0, nd1.xyz));
            float nDist = (1.0f - nDot) / (D.sigmaNormal * D.sigmaNormal + 1e-4f);
            float dz = fabs(z0 - nd1.w) / max(0.12f, z0 * D.sigmaDepth);

            float w = kW[abs(dx)] * kW[abs(dy)] * exp(-cDist - aDist - nDist - dz * dz);
            sum += c1 * w;
            wSum += w;
        }
    }
    outColor[idx] = float4(sum / max(wSum, 1e-5f), 1.0f);
}

// ---------------- Kernel 3a/3b: Fast Silky 2-Pass Separable Gaussian Bloom ----------------
kernel void kernel_bloom_h(
    constant FrameParams& P [[buffer(0)]],
    device const float4* hdrColor [[buffer(1)]],
    device float4* outBloom [[buffer(2)]],
    uint2 gid [[thread_position_in_grid]])
{
    if (gid.x >= P.width || gid.y >= P.height) return;
    int x = int(gid.x), y = int(gid.y);
    float3 sum = float3(0.0f);
    float wSum = 0.0f;
    const int R = 10;
    for (int dx = -R; dx <= R; dx++) {
        int sx = clamp(x + dx, 0, int(P.width) - 1);
        float3 c = hdrColor[uint(y) * P.width + uint(sx)].xyz;
        float lum = dot(c, float3(0.2126f, 0.7152f, 0.0722f));
        float br = smoothstep(1.1f, 3.8f, lum);
        float w = exp(-float(dx * dx) / (2.0f * 4.5f * 4.5f));
        sum += min(c, float3(10.0f)) * br * w;
        wSum += w;
    }
    outBloom[gid.y * P.width + gid.x] = float4(sum / max(wSum, 1e-4f), 1.0f);
}

kernel void kernel_bloom_v(
    constant FrameParams& P [[buffer(0)]],
    device const float4* inBloom [[buffer(1)]],
    device float4* outBloom [[buffer(2)]],
    uint2 gid [[thread_position_in_grid]])
{
    if (gid.x >= P.width || gid.y >= P.height) return;
    int x = int(gid.x), y = int(gid.y);
    float3 sum = float3(0.0f);
    float wSum = 0.0f;
    const int R = 10;
    for (int dy = -R; dy <= R; dy++) {
        int sy = clamp(y + dy, 0, int(P.height) - 1);
        float w = exp(-float(dy * dy) / (2.0f * 4.5f * 4.5f));
        sum += inBloom[uint(sy) * P.width + uint(x)].xyz * w;
        wSum += w;
    }
    outBloom[gid.y * P.width + gid.x] = float4(sum / max(wSum, 1e-4f), 1.0f);
}

// ---------------- Kernel 4: ACES Filmic Tone Mapping + Per-Act Cinema Grade ----------------
inline float3 acesFilm(float3 x) {
    float a = 2.51f, b = 0.03f, c = 2.43f, d = 0.59f, e = 0.14f;
    return clamp((x * (a * x + b)) / (x * (c * x + d) + e), 0.0f, 1.0f);
}

kernel void kernel_post(
    constant FrameParams& P [[buffer(0)]],
    device const float4* hdrColor [[buffer(1)]],
    device const float4* bloomColor [[buffer(2)]],
    device uchar* outRGB [[buffer(3)]],
    uint2 gid [[thread_position_in_grid]])
{
    if (gid.x >= P.width || gid.y >= P.height) return;
    uint idx = gid.y * P.width + gid.x;

    float3 col = hdrColor[idx].xyz + bloomColor[idx].xyz * 0.65f;
    col *= P.camFwdExp.w;
    col = acesFilm(col);

    float lum = dot(col, float3(0.2126f, 0.7152f, 0.0722f));
    float mood = P.fogTintMood.w;
    if (mood < 0.5f) {
        // Cool Scarwall moonlit shadows + amber fire highlights
        col = mix(col * float3(0.86f, 0.94f, 1.12f), col * float3(1.06f, 1.00f, 0.93f), smoothstep(0.12f, 0.72f, lum));
    } else if (mood < 1.5f) {
        // Hounds combat: punchy scorched charcoal shadows + blazing fire/frost contrast
        col = mix(col * float3(0.92f, 0.90f, 0.98f), col * float3(1.08f, 1.01f, 0.95f), smoothstep(0.15f, 0.75f, lum));
    } else if (mood < 2.5f) {
        // Dead Lady bedroom: romantic candlelit plum-indigo shadows + warm ivory/gold highlights
        col = mix(col * float3(0.94f, 0.88f, 1.06f), col * float3(1.07f, 0.98f, 0.90f), smoothstep(0.12f, 0.72f, lum));
    } else if (mood < 3.5f) {
        // Umbral Dragon: deep violet-cobalt shadows + electric cyan/amethyst highlights
        col = mix(col * float3(0.92f, 0.86f, 1.15f), col * float3(1.02f, 0.98f, 1.08f), smoothstep(0.15f, 0.75f, lum));
    } else {
        // Golden dawn finale: warm rose-amber morning sun over cool blue stone shadows!
        col = mix(col * float3(0.90f, 0.95f, 1.06f), col * float3(1.10f, 1.01f, 0.88f), smoothstep(0.12f, 0.70f, lum));
    }
    col = mix(col, col * col * (3.0f - 2.0f * col), 0.16f);

    // Cinema lens vignette
    float2 uvc = float2(float(gid.x) / float(P.width), float(gid.y) / float(P.height)) * 2.0f - 1.0f;
    float vig = 1.0f - 0.34f * dot(uvc * float2(0.85f, 1.0f), uvc * float2(0.85f, 1.0f));
    col *= clamp(vig, 0.44f, 1.0f);

    // Fine 35mm organic grain
    uint gseed = pcg_hash(idx * 313u + P.frameIndex * 7919u);
    float grain = (float(gseed & 0xFFFFu) / 65536.0f - 0.5f) * 0.013f;
    col = clamp(col + grain, 0.0f, 1.0f);

    col = pow(col, float3(1.0f / 2.2f));

    uint outIdx = idx * 3u;
    outRGB[outIdx + 0u] = uchar(clamp(col.x * 255.0f + 0.5f, 0.0f, 255.0f));
    outRGB[outIdx + 1u] = uchar(clamp(col.y * 255.0f + 0.5f, 0.0f, 255.0f));
    outRGB[outIdx + 2u] = uchar(clamp(col.z * 255.0f + 0.5f, 0.0f, 255.0f));
}
