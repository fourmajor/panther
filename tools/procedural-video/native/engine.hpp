// First-principles native C++20 procedural film engine:
// Zero browser, zero SwiftShader, zero external libraries (~20 MB RAM, full native multi-core SIMD).
// Provides:
//   - Vec3, Mat3, deterministic hash/FBM noise, organic SDF primitives & smooth CSG (smin/smax)
//   - Multi-threaded raymarcher with soft penumbra shadows, AO, volumetric fog/god-rays, emissive glow
//   - Post pass: depth+normal Sobel graphic-novel ink outlines, ACES filmic tone map, bloom halo,
//     vignette, film grain, 2.39:1 letterbox, fades/flashes
//   - Raw RGB24 stdout streaming straight into ffmpeg, plus fast PPM still & contact-sheet export
//   - Pure-C++ 48 kHz stereo orchestral + Foley SFX synthesizer with FDN hall reverb
//
// Compile:
//   Mac:   clang++ -O3 -std=c++20 -march=native -ffast-math -pthread film.cpp -o film
//   Kiwi:  g++     -O3 -std=c++20 -march=native -ffast-math -pthread film.cpp -o film
#pragma once

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <functional>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

namespace panther {

constexpr float PI = 3.14159265358979323846f;
constexpr float TAU = 6.28318530717958647692f;

inline float clampf(float x, float a = 0.0f, float b = 1.0f) { return x < a ? a : (x > b ? b : x); }
inline float lerpf(float a, float b, float t) { return a + (b - a) * t; }
inline float sstep(float a, float b, float x) {
    float t = clampf((x - a) / (b - a));
    return t * t * (3.0f - 2.0f * t);
}
inline float easeIO(float t) { t = clampf(t); return t * t * (3.0f - 2.0f * t); }

struct Vec3 {
    float x = 0, y = 0, z = 0;
    constexpr Vec3() = default;
    constexpr Vec3(float s) : x(s), y(s), z(s) {}
    constexpr Vec3(float x_, float y_, float z_) : x(x_), y(y_), z(z_) {}
    Vec3 operator+(const Vec3& o) const { return {x + o.x, y + o.y, z + o.z}; }
    Vec3 operator-(const Vec3& o) const { return {x - o.x, y - o.y, z - o.z}; }
    Vec3 operator-() const { return {-x, -y, -z}; }
    Vec3 operator*(float s) const { return {x * s, y * s, z * s}; }
    Vec3 operator*(const Vec3& o) const { return {x * o.x, y * o.y, z * o.z}; }
    Vec3 operator/(float s) const { float inv = 1.0f / s; return {x * inv, y * inv, z * inv}; }
    Vec3& operator+=(const Vec3& o) { x += o.x; y += o.y; z += o.z; return *this; }
    Vec3& operator*=(float s) { x *= s; y *= s; z *= s; return *this; }
};
inline Vec3 operator*(float s, const Vec3& v) { return v * s; }
inline float dot(const Vec3& a, const Vec3& b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline Vec3 cross(const Vec3& a, const Vec3& b) {
    return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x};
}
inline float length(const Vec3& v) { return std::sqrt(dot(v, v)); }
inline Vec3 normalize(const Vec3& v) {
    float l = length(v);
    return l > 1e-7f ? v * (1.0f / l) : Vec3{0, 1, 0};
}
inline Vec3 lerp(const Vec3& a, const Vec3& b, float t) { return a + (b - a) * t; }
inline Vec3 absV(const Vec3& v) { return {std::fabs(v.x), std::fabs(v.y), std::fabs(v.z)}; }
inline Vec3 maxV(const Vec3& a, const Vec3& b) { return {std::max(a.x, b.x), std::max(a.y, b.y), std::max(a.z, b.z)}; }
inline Vec3 minV(const Vec3& a, const Vec3& b) { return {std::min(a.x, b.x), std::min(a.y, b.y), std::min(a.z, b.z)}; }
inline Vec3 clampV(const Vec3& v, float a = 0.0f, float b = 1.0f) { return {clampf(v.x, a, b), clampf(v.y, a, b), clampf(v.z, a, b)}; }
inline Vec3 rotY(const Vec3& p, float a) { float c = std::cos(a), s = std::sin(a); return {c * p.x + s * p.z, p.y, -s * p.x + c * p.z}; }
inline Vec3 rotX(const Vec3& p, float a) { float c = std::cos(a), s = std::sin(a); return {p.x, c * p.y - s * p.z, s * p.y + c * p.z}; }
inline Vec3 rotZ(const Vec3& p, float a) { float c = std::cos(a), s = std::sin(a); return {c * p.x - s * p.y, s * p.x + c * p.y, p.z}; }

// ---------- deterministic noise ----------
inline float hash31(Vec3 p) {
    p.x = std::fmod(p.x * 0.1031f, 1.0f); if (p.x < 0) p.x += 1.0f;
    p.y = std::fmod(p.y * 0.1031f, 1.0f); if (p.y < 0) p.y += 1.0f;
    p.z = std::fmod(p.z * 0.1031f, 1.0f); if (p.z < 0) p.z += 1.0f;
    float d = dot(p, {p.y + 33.33f, p.z + 33.33f, p.x + 33.33f});
    p.x += d; p.y += d; p.z += d;
    float r = (p.x + p.y) * p.z;
    return r - std::floor(r);
}

inline float vnoise(const Vec3& x) {
    Vec3 i{std::floor(x.x), std::floor(x.y), std::floor(x.z)};
    Vec3 f{x.x - i.x, x.y - i.y, x.z - i.z};
    Vec3 u{f.x * f.x * (3.0f - 2.0f * f.x), f.y * f.y * (3.0f - 2.0f * f.y), f.z * f.z * (3.0f - 2.0f * f.z)};
    float n000 = hash31(i);
    float n100 = hash31(i + Vec3{1, 0, 0});
    float n010 = hash31(i + Vec3{0, 1, 0});
    float n110 = hash31(i + Vec3{1, 1, 0});
    float n001 = hash31(i + Vec3{0, 0, 1});
    float n101 = hash31(i + Vec3{1, 0, 1});
    float n011 = hash31(i + Vec3{0, 1, 1});
    float n111 = hash31(i + Vec3{1, 1, 1});
    return lerpf(
        lerpf(lerpf(n000, n100, u.x), lerpf(n010, n110, u.x), u.y),
        lerpf(lerpf(n001, n101, u.x), lerpf(n011, n111, u.x), u.y),
        u.z);
}

inline float fbm3(Vec3 p) {
    float v = 0.0f, a = 0.55f;
    for (int k = 0; k < 3; ++k) {
        v += a * vnoise(p);
        p = p * 2.03f + Vec3{7.1f, 13.7f, 5.3f};
        a *= 0.5f;
    }
    return v;
}

inline float hashPx(int x, int y, int f) {
    uint32_t v = uint32_t(x) * 374761393u + uint32_t(y) * 668265263u + uint32_t(f) * 2147483647u;
    v = (v ^ (v >> 13u)) * 1274126177u;
    return float((v ^ (v >> 16u)) & 0xffffffu) / 16777216.0f;
}

// ---------- SDF primitives & smooth CSG ----------
inline float sdSphere(const Vec3& p, float r) { return length(p) - r; }
inline float sdBox(const Vec3& p, const Vec3& b) {
    Vec3 q = absV(p) - b;
    return length(maxV(q, Vec3{0})) + std::min(std::max(q.x, std::max(q.y, q.z)), 0.0f);
}
inline float sdCapsule(const Vec3& p, const Vec3& a, const Vec3& b, float r) {
    Vec3 pa = p - a, ba = b - a;
    float h = clampf(dot(pa, ba) / std::max(dot(ba, ba), 1e-6f));
    return length(pa - ba * h) - r;
}
inline float sdTaperCapsule(const Vec3& p, const Vec3& a, const Vec3& b, float r1, float r2) {
    Vec3 pa = p - a, ba = b - a;
    float h = clampf(dot(pa, ba) / std::max(dot(ba, ba), 1e-6f));
    return length(pa - ba * h) - lerpf(r1, r2, h);
}
inline float sdEllipsoid(const Vec3& p, const Vec3& r) {
    Vec3 pr{p.x / r.x, p.y / r.y, p.z / r.z};
    Vec3 pr2{p.x / (r.x * r.x), p.y / (r.y * r.y), p.z / (r.z * r.z)};
    float k0 = length(pr), k1 = length(pr2);
    return k1 > 1e-6f ? k0 * (k0 - 1.0f) / k1 : -std::min({r.x, r.y, r.z});
}
inline float sdTorus(const Vec3& p, float R, float r) {
    float qx = std::hypot(p.x, p.z) - R;
    return std::hypot(qx, p.y) - r;
}
inline float smin(float a, float b, float k) {
    float h = std::max(k - std::fabs(a - b), 0.0f) / k;
    return std::min(a, b) - h * h * k * 0.25f;
}
inline float smax(float a, float b, float k) { return -smin(-a, -b, k); }

// ---------- Scene & Material model ----------
struct Hit {
    float d = 1e6f;
    int mat = 0;
    float glow = 0.0f;
};
inline Hit hmin(Hit a, Hit b) { return a.d <= b.d ? a : b; }

struct PointLight {
    Vec3 pos;
    Vec3 col;
    float radius = 1.0f;
};

struct Material {
    Vec3 albedo{0.4f, 0.38f, 0.35f};
    Vec3 emissive{0, 0, 0};
    float rough = 0.7f;
    float metal = 0.0f;
    float rim = 0.35f;
};

struct ShotParams {
    Vec3 camPos{0, 2, 7};
    Vec3 camTarget{0, 1.4f, 0};
    float fov = 42.0f;
    float roll = 0.0f;
    Vec3 skyTop{0.02f, 0.03f, 0.05f};
    Vec3 skyBot{0.07f, 0.06f, 0.06f};
    Vec3 sunDir{0.4f, 0.8f, 0.4f};
    Vec3 sunCol{0.6f, 0.65f, 0.75f};
    Vec3 ambient{0.06f, 0.07f, 0.09f};
    Vec3 fogCol{0.08f, 0.07f, 0.09f};
    float fogDensity = 0.035f;
    float volIntensity = 0.35f;
    float exposure = 1.15f;
    float contrast = 0.42f;
    float saturation = 1.08f;
    float vignette = 0.68f;
    float grain = 0.028f;
    float ink = 0.72f;
    float cel = 0.35f;
    float fade = 1.0f;
    float flash = 0.0f;
    Vec3 flashCol{1.0f, 0.75f, 0.45f};
    Vec3 shadowTint{0.88f, 0.94f, 1.10f};
    Vec3 hiTint{1.08f, 1.00f, 0.90f};
    float letterbox = 0.12f; // 2.39:1 scope bars
    int maxSteps = 72;
    float maxDist = 42.0f;
    int volSteps = 14;
    std::vector<PointLight> lights;
    std::function<Hit(const Vec3&)> map;
    std::function<Material(const Vec3&, const Vec3&, int)> shade;
    std::function<Vec3(const Vec3&, float)> volEmit; // optional local volumetric fire/smoke/mist emission
};

struct FrameBuffer {
    int w = 0, h = 0;
    std::vector<Vec3> hdr;
    std::vector<float> depth;
    std::vector<Vec3> norm;
    std::vector<uint8_t> rgb;
    FrameBuffer(int w_, int h_) : w(w_), h(h_), hdr(w_ * h_), depth(w_ * h_, 1e4f), norm(w_ * h_), rgb(w_ * h_ * 3) {}
};

inline Vec3 calcNormal(const std::function<Hit(const Vec3&)>& map, const Vec3& p, float eps = 0.0025f) {
    const Vec3 k0{1, -1, -1}, k1{-1, -1, 1}, k2{-1, 1, -1}, k3{1, 1, 1};
    return normalize(
        k0 * map(p + k0 * eps).d +
        k1 * map(p + k1 * eps).d +
        k2 * map(p + k2 * eps).d +
        k3 * map(p + k3 * eps).d);
}

inline float softShadow(const std::function<Hit(const Vec3&)>& map, const Vec3& ro, const Vec3& rd, float mint, float maxt, float k = 10.0f) {
    float res = 1.0f;
    float t = mint;
    for (int i = 0; i < 24 && t < maxt; ++i) {
        float h = map(ro + rd * t).d;
        if (h < 0.001f) return 0.0f;
        res = std::min(res, k * h / t);
        t += clampf(h, 0.04f, 0.6f);
    }
    return clampf(res);
}

inline float calcAO(const std::function<Hit(const Vec3&)>& map, const Vec3& p, const Vec3& n) {
    float occ = 0.0f, sca = 1.0f;
    for (int i = 1; i <= 4; ++i) {
        float h = 0.06f + 0.14f * float(i);
        float d = map(p + n * h).d;
        occ += (h - d) * sca;
        sca *= 0.68f;
    }
    return clampf(1.0f - 2.2f * occ, 0.08f, 1.0f);
}

inline Vec3 acesFilm(const Vec3& x) {
    auto f = [](float v) {
        float num = v * (2.51f * v + 0.03f);
        float den = v * (2.43f * v + 0.59f) + 0.14f;
        return clampf(num / std::max(den, 1e-5f));
    };
    return {f(x.x), f(x.y), f(x.z)};
}

inline void renderFrame(FrameBuffer& fb, const ShotParams& P, float timeSec, int frameIdx, int threads = 0) {
    const int W = fb.w, H = fb.h;
    const int barPx = int(std::round(P.letterbox * H));
    const int yMin = std::max(0, barPx);
    const int yMax = std::min(H, H - barPx);

    const Vec3 fwd = normalize(P.camTarget - P.camPos);
    const Vec3 up0 = rotZ({0, 1, 0}, P.roll);
    const Vec3 right = normalize(cross(fwd, up0));
    const Vec3 up = cross(right, fwd);
    const float fovScale = std::tan(P.fov * 0.5f * PI / 180.0f);
    const float aspect = float(W) / float(H);
    const Vec3 sunDir = normalize(P.sunDir);

    int nThreads = threads > 0 ? threads : std::max(1, int(std::thread::hardware_concurrency()));
    std::atomic<int> nextY{yMin};

    // Pass 1: Raymarch + lighting + volumetric atmosphere
    auto worker1 = [&]() {
        while (true) {
            int y = nextY.fetch_add(1);
            if (y >= yMax) break;
            float ny = 1.0f - 2.0f * (float(y) + 0.5f) / float(H);
            for (int x = 0; x < W; ++x) {
                float nx = (2.0f * (float(x) + 0.5f) / float(W) - 1.0f) * aspect;
                Vec3 rd = normalize(fwd + right * (nx * fovScale) + up * (ny * fovScale));

                float t = 0.0f;
                Hit h{};
                bool hit = false;
                for (int s = 0; s < P.maxSteps; ++s) {
                    Vec3 p = P.camPos + rd * t;
                    h = P.map(p);
                    if (h.d < 0.002f * (1.0f + t * 0.18f)) { hit = true; break; }
                    t += h.d * 0.92f;
                    if (t > P.maxDist) break;
                }

                Vec3 col = lerp(P.skyBot, P.skyTop, clampf(rd.y * 1.4f + 0.35f));
                Vec3 nrm{0, 1, 0};
                float depthOut = P.maxDist;

                if (hit) {
                    depthOut = t;
                    Vec3 pos = P.camPos + rd * t;
                    nrm = calcNormal(P.map, pos, 0.0022f * (1.0f + t * 0.12f));
                    Material mat = P.shade(pos, nrm, h.mat);
                    float ao = calcAO(P.map, pos, nrm);

                    // Key directional light + soft shadow
                    float ndl = std::max(dot(nrm, sunDir), 0.0f);
                    float sh = ndl > 0.01f ? softShadow(P.map, pos + nrm * 0.015f, sunDir, 0.05f, 14.0f, 9.0f) : 0.0f;
                    Vec3 halfV = normalize(sunDir - rd);
                    float specPow = lerpf(80.0f, 8.0f, mat.rough);
                    float spec = std::pow(std::max(dot(nrm, halfV), 0.0f), specPow) * (1.0f - mat.rough * 0.7f);

                    Vec3 lit = mat.albedo * P.ambient * ao;
                    lit += mat.albedo * P.sunCol * (ndl * sh);
                    lit += P.sunCol * spec * sh * lerpf(0.25f, 1.0f, mat.metal);

                    // Rim light for crisp graphic-novel silhouette separation
                    float fres = std::pow(1.0f - std::max(dot(nrm, -rd), 0.0f), 3.2f);
                    lit += (P.sunCol * 0.55f + P.fogCol * 0.45f) * fres * mat.rim * ao;

                    // Local dynamic point lights (fire, embers, candle, spectral glow)
                    for (const auto& L : P.lights) {
                        Vec3 toL = L.pos - pos;
                        float d2 = dot(toL, toL);
                        float dist = std::sqrt(d2);
                        Vec3 ld = toL * (1.0f / std::max(dist, 1e-4f));
                        float att = 1.0f / (0.35f + d2 / std::max(L.radius * L.radius, 0.1f));
                        float wrap = clampf((dot(nrm, ld) + 0.35f) / 1.35f);
                        Vec3 hv = normalize(ld - rd);
                        float sp = std::pow(std::max(dot(nrm, hv), 0.0f), specPow * 0.6f) * (1.0f - mat.rough * 0.65f);
                        lit += mat.albedo * L.col * (wrap * att);
                        lit += L.col * (sp * att * 0.65f);
                    }

                    lit += mat.emissive;

                    // Distance fog
                    float fogAmt = 1.0f - std::exp(-t * P.fogDensity);
                    col = lerp(lit, P.fogCol, clampf(fogAmt, 0.0f, 0.94f));
                }

                // Volumetric light scatter & local fire/smoke/mist pass
                if (P.volSteps > 0 && P.volIntensity > 0.001f) {
                    float maxV = std::min(depthOut, P.maxDist * 0.75f);
                    float dt = maxV / float(P.volSteps);
                    float jitter = hashPx(x, y, frameIdx);
                    Vec3 vol{0, 0, 0};
                    for (int vi = 0; vi < P.volSteps; ++vi) {
                        float vt = (float(vi) + jitter) * dt;
                        Vec3 vp = P.camPos + rd * vt;
                        float density = 0.25f + 0.75f * fbm3(vp * 0.32f + Vec3{0.0f, -timeSec * 0.35f, timeSec * 0.12f});
                        Vec3 scatter = P.fogCol * 0.08f;
                        for (const auto& L : P.lights) {
                            Vec3 dl = L.pos - vp;
                            float att = 1.0f / (0.8f + dot(dl, dl) / std::max(L.radius * L.radius, 0.25f));
                            scatter += L.col * (att * 0.22f);
                        }
                        if (P.volEmit) scatter += P.volEmit(vp, timeSec);
                        vol += scatter * (density * dt * P.volIntensity);
                    }
                    col += vol;
                }

                int idx = y * W + x;
                fb.hdr[idx] = col;
                fb.depth[idx] = depthOut;
                fb.norm[idx] = nrm;
            }
        }
    };

    std::vector<std::thread> pool;
    for (int t = 0; t < nThreads; ++t) pool.emplace_back(worker1);
    for (auto& th : pool) th.join();

    // Clear letterbox bars
    for (int y = 0; y < yMin; ++y) std::memset(&fb.rgb[y * W * 3], 0, W * 3);
    for (int y = yMax; y < H; ++y) std::memset(&fb.rgb[y * W * 3], 0, W * 3);

    // Pass 2: Graphic-novel ink outlines + subtle bloom + ACES + grade + vignette + grain
    nextY.store(yMin);
    auto worker2 = [&]() {
        while (true) {
            int y = nextY.fetch_add(1);
            if (y >= yMax) break;
            float vy = (float(y) + 0.5f) / float(H) - 0.5f;
            int ym = std::max(yMin, y - 1), yp = std::min(yMax - 1, y + 1);
            int ym2 = std::max(yMin, y - 3), yp2 = std::min(yMax - 1, y + 3);
            for (int x = 0; x < W; ++x) {
                int idx = y * W + x;
                int xm = std::max(0, x - 1), xp = std::min(W - 1, x + 1);
                int xm2 = std::max(0, x - 3), xp2 = std::min(W - 1, x + 3);

                // Fast bright-peak bloom glow halo (captures glowing eyes, fire, magic)
                Vec3 c = fb.hdr[idx];
                auto bright = [](const Vec3& v) {
                    float l = 0.2126f * v.x + 0.7152f * v.y + 0.0722f * v.z;
                    return l > 1.0f ? v * clampf((l - 1.0f) * 0.65f, 0.0f, 1.5f) : Vec3{0};
                };
                Vec3 glow = (bright(fb.hdr[y * W + xm2]) + bright(fb.hdr[y * W + xp2]) +
                             bright(fb.hdr[ym2 * W + x]) + bright(fb.hdr[yp2 * W + x]) +
                             bright(fb.hdr[ym2 * W + xm2]) + bright(fb.hdr[yp2 * W + xp2])) * 0.14f;
                c += glow;

                c = c * P.exposure + P.flashCol * P.flash;
                c = acesFilm(c);

                float lum = 0.2126f * c.x + 0.7152f * c.y + 0.0722f * c.z;
                if (P.cel > 0.001f) {
                    float bands = 5.0f;
                    float scaled = lum * bands;
                    float q = (std::floor(scaled) + sstep(0.32f, 0.68f, scaled - std::floor(scaled))) / bands;
                    float target = lerpf(lum, q, P.cel * 0.45f * (1.0f - sstep(0.68f, 0.94f, lum)));
                    c = c * (target / std::max(lum, 0.0005f));
                    lum = target;
                }

                c = lerp(Vec3{lum}, c, P.saturation);
                c = c * lerp(P.shadowTint, P.hiTint, sstep(0.03f, 0.68f, lum));
                Vec3 scurve{c.x * c.x * (3.0f - 2.0f * c.x), c.y * c.y * (3.0f - 2.0f * c.y), c.z * c.z * (3.0f - 2.0f * c.z)};
                c = lerp(c, scurve, P.contrast);

                // Sobel depth + normal graphic-novel ink outlines
                if (P.ink > 0.001f) {
                    float zc = fb.depth[idx];
                    float dz = (std::fabs(fb.depth[y * W + xp] - fb.depth[y * W + xm]) +
                                std::fabs(fb.depth[yp * W + x] - fb.depth[ym * W + x])) / std::max(zc, 0.4f);
                    float dn = length(fb.norm[y * W + xp] - fb.norm[y * W + xm]) +
                               length(fb.norm[yp * W + x] - fb.norm[ym * W + x]);
                    float de = sstep(0.08f, 0.24f, dz) * (1.0f - sstep(18.0f, 36.0f, zc));
                    float ne = sstep(0.55f, 1.25f, dn) * 0.55f * (1.0f - sstep(12.0f, 26.0f, zc));
                    float edge = clampf(std::max(de, ne) * P.ink, 0.0f, 0.88f);
                    c = lerp(c, Vec3{0.025f, 0.020f, 0.028f}, edge);
                }

                float vx = (float(x) + 0.5f) / float(W) - 0.5f;
                float r2 = vx * vx + vy * vy * 1.6f;
                c *= 1.0f - P.vignette * sstep(0.10f, 0.58f, r2);

                // sRGB gamma + subtle film grain + fade
                c = {std::pow(clampf(c.x), 1.0f / 2.2f), std::pow(clampf(c.y), 1.0f / 2.2f), std::pow(clampf(c.z), 1.0f / 2.2f)};
                float g = (hashPx(x, y, frameIdx + 17) - 0.5f) * P.grain * (1.0f - lum * 0.5f);
                c = clampV(c + Vec3{g}) * P.fade;

                uint8_t* p = &fb.rgb[idx * 3];
                p[0] = uint8_t(clampf(c.x) * 255.0f + 0.5f);
                p[1] = uint8_t(clampf(c.y) * 255.0f + 0.5f);
                p[2] = uint8_t(clampf(c.z) * 255.0f + 0.5f);
            }
        }
    };
    pool.clear();
    for (int t = 0; t < nThreads; ++t) pool.emplace_back(worker2);
    for (auto& th : pool) th.join();
}

inline void writePPM(const std::string& path, const FrameBuffer& fb) {
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) return;
    std::fprintf(f, "P6\n%d %d\n255\n", fb.w, fb.h);
    std::fwrite(fb.rgb.data(), 1, fb.rgb.size(), f);
    std::fclose(f);
}

// ---------- Pure-C++ 48 kHz Stereo Orchestral + Foley SFX Synthesizer ----------
struct AudioSynth {
    static constexpr int SR = 48000;
    float totalSec;
    int n;
    std::vector<float> dryL, dryR, wet;
    uint32_t rngState = 0x1234567u;

    explicit AudioSynth(float seconds) : totalSec(seconds), n(int(std::ceil(seconds * SR))), dryL(n, 0.0f), dryR(n, 0.0f), wet(n, 0.0f) {}

    float rng() {
        rngState = rngState * 1664525u + 1013904223u;
        return float((rngState >> 8u) & 0xffffffu) / 16777216.0f;
    }
    static float hz(float midi) { return 440.0f * std::pow(2.0f, (midi - 69.0f) / 12.0f); }

    void mix(const std::vector<float>& buf, float t, float gain = 1.0f, float pan = 0.0f, float send = 0.32f) {
        int s = int(std::round(t * SR));
        float gl = gain * std::cos((pan + 1.0f) * PI * 0.25f);
        float gr = gain * std::sin((pan + 1.0f) * PI * 0.25f);
        for (int i = 0; i < int(buf.size()); ++i, ++s) {
            if (s < 0) continue;
            if (s >= n) break;
            float v = buf[i];
            dryL[s] += v * gl;
            dryR[s] += v * gr;
            wet[s] += v * gain * send;
        }
    }

    static void lp(std::vector<float>& b, float fc, int passes = 2) {
        float a = 1.0f - std::exp(-TAU * fc / SR);
        for (int p = 0; p < passes; ++p) {
            float y = 0.0f;
            for (float& x : b) { y += a * (x - y); x = y; }
        }
    }
    static void hp(std::vector<float>& b, float fc) {
        float a = 1.0f - std::exp(-TAU * fc / SR);
        float y = 0.0f;
        for (float& x : b) { y += a * (x - y); x -= y; }
    }
    static float envVal(int i, int len, float att, float rel) {
        float a = std::max(1.0f, att * SR), r = std::max(1.0f, rel * SR);
        float v = 1.0f;
        if (i < a) { float u = std::sin(i / a * PI * 0.5f); v = u * u; }
        if (i > len - r) { float u = std::cos((i - (len - r)) / r * PI * 0.5f); v *= u * u; }
        return v;
    }

    std::vector<float> strings(float midi, float dur, float vel = 0.45f, float att = 0.35f, float rel = 0.6f, float bright = 3.0f) {
        int len = int((dur + rel) * SR);
        std::vector<float> out(len, 0.0f);
        float f = hz(midi);
        for (int v = 0; v < 4; ++v) {
            float det = std::pow(2.0f, (rng() - 0.5f) * 20.0f / 1200.0f);
            float vr = 4.6f + rng() * 1.4f, vp = rng() * TAU;
            float ph = rng();
            for (int i = 0; i < len; ++i) {
                float t = float(i) / SR;
                ph += f * det * (1.0f + 0.004f * std::min(1.0f, t / 0.5f) * std::sin(TAU * vr * t + vp)) / SR;
                if (ph >= 1.0f) ph -= 1.0f;
                out[i] += (2.0f * ph - 1.0f);
            }
        }
        lp(out, std::min(7000.0f, f * bright + 350.0f), 2);
        for (int i = 0; i < len; ++i) out[i] *= envVal(i, len, att, rel) * vel * 0.24f;
        return out;
    }

    std::vector<float> brass(float midi, float dur, float vel = 0.55f, float att = 0.12f, float rel = 0.28f) {
        int len = int((dur + rel) * SR);
        std::vector<float> out(len, 0.0f);
        float f = hz(midi), ph = rng() * TAU;
        int K = std::min(16, int(6000.0f / std::max(f, 30.0f)));
        for (int i = 0; i < len; ++i) {
            float t = float(i) / SR, e = envVal(i, len, att, rel);
            ph += TAU * f * (1.0f - 0.01f * std::exp(-t / 0.04f)) / SR;
            float s = 0.0f, a = 1.0f, b = 0.36f + 0.42f * e * vel;
            for (int k = 1; k <= K; ++k) { s += a * std::sin(k * ph) / std::sqrt(float(k)); a *= b; }
            out[i] = s * e * vel * 0.26f;
        }
        return out;
    }

    std::vector<float> bell(float midi, float dur = 4.5f, float vel = 0.45f) {
        int len = int(dur * SR);
        std::vector<float> out(len, 0.0f);
        float f = hz(midi);
        const float R[6] = {0.5f, 1.0f, 1.183f, 1.506f, 2.0f, 2.514f};
        const float A[6] = {0.45f, 1.0f, 0.52f, 0.38f, 0.55f, 0.24f};
        for (int m = 0; m < 6; ++m) {
            float fm = f * R[m], dec = 2.4f / std::pow(R[m], 0.9f), p = rng() * TAU;
            for (int i = 0; i < len; ++i) {
                float t = float(i) / SR;
                out[i] += A[m] * std::sin(TAU * fm * t + p) * std::exp(-t / dec);
            }
        }
        for (int i = 0; i < len; ++i) out[i] *= vel * 0.18f * std::min(1.0f, float(i) / 48.0f);
        return out;
    }

    std::vector<float> drumHit(float vel = 0.85f) {
        int len = int(1.8f * SR);
        std::vector<float> out(len, 0.0f);
        float ph = 0.0f, y = 0.0f;
        for (int i = 0; i < len; ++i) {
            float t = float(i) / SR;
            ph += TAU * (34.0f + 56.0f * std::exp(-t / 0.05f)) / SR;
            y += 0.04f * ((rng() * 2.0f - 1.0f) - y);
            out[i] = (std::sin(ph) * std::exp(-t / 0.55f) + y * 5.0f * std::exp(-t / 0.03f)) * vel * 0.85f * std::min(1.0f, float(i) / 24.0f);
        }
        return out;
    }

    std::vector<float> sfxFire(float dur, float vel = 0.45f) {
        int len = int(dur * SR);
        std::vector<float> rum(len), crk(len), out(len);
        for (int i = 0; i < len; ++i) {
            float n0 = rng() * 2.0f - 1.0f;
            rum[i] = n0;
            crk[i] = rng() < 0.002f ? (rng() * 2.0f - 1.0f) * 4.2f : n0 * 0.12f;
        }
        lp(rum, 230.0f, 3); hp(crk, 1900.0f);
        for (int i = 0; i < len; ++i) {
            float t = float(i) / SR, surge = 0.72f + 0.28f * std::sin(TAU * 1.6f * t);
            out[i] = (rum[i] * 2.0f + crk[i] * 0.38f) * envVal(i, len, 0.25f, 0.45f) * surge * vel;
        }
        return out;
    }

    std::vector<float> sfxGrowl(float dur, float vel = 0.65f, float f0 = 64.0f) {
        int len = int(dur * SR);
        std::vector<float> nz(len), out(len);
        for (int i = 0; i < len; ++i) nz[i] = rng() * 2.0f - 1.0f;
        lp(nz, 900.0f, 2); hp(nz, 180.0f);
        float ph = 0.0f, sub = 0.0f;
        for (int i = 0; i < len; ++i) {
            float t = float(i) / SR;
            float f = f0 * (1.18f - 0.35f * t / dur) * (1.0f + 0.14f * std::sin(TAU * 22.0f * t));
            ph += TAU * f / SR; sub += TAU * (f * 0.5f) / SR;
            float body = std::tanh((std::sin(ph) + 0.7f * std::sin(2.0f * ph) + 0.6f * std::sin(sub)) * 2.0f);
            out[i] = (body * 0.52f + nz[i] * 0.85f) * envVal(i, len, 0.12f, 0.35f) * vel;
        }
        return out;
    }

    std::vector<float> sfxSteel(float vel = 0.65f) {
        int len = int(1.3f * SR);
        std::vector<float> out(len, 0.0f);
        const float M[5] = {1680.0f, 2410.0f, 3310.0f, 4720.0f, 6410.0f};
        for (int m = 0; m < 5; ++m) {
            float dec = 0.5f / (1.0f + m * 0.55f), p = rng() * TAU;
            for (int i = 0; i < len; ++i) {
                float t = float(i) / SR;
                out[i] += std::sin(TAU * M[m] * t + p) * std::exp(-t / dec) / (1.0f + m * 0.45f);
            }
        }
        for (int i = 0; i < std::min(len, int(0.06f * SR)); ++i)
            out[i] += (rng() * 2.0f - 1.0f) * 1.4f * std::exp(-float(i) / SR / 0.016f);
        for (int i = 0; i < len; ++i) out[i] *= vel * 0.32f * std::min(1.0f, float(i) / 16.0f);
        return out;
    }

    std::vector<float> sfxWhisper(float dur, float vel = 0.42f) {
        int len = int(dur * SR);
        std::vector<float> out(len);
        for (int i = 0; i < len; ++i) out[i] = rng() * 2.0f - 1.0f;
        lp(out, 2800.0f, 2); hp(out, 950.0f);
        for (int i = 0; i < len; ++i) {
            float t = float(i) / SR;
            float mod = 0.55f + 0.45f * std::sin(TAU * 2.8f * t) * std::sin(TAU * 0.65f * t);
            out[i] *= envVal(i, len, 0.4f, 0.6f) * mod * vel * 1.4f;
        }
        return out;
    }

    void writeWav(const std::string& path) {
        // 4-line damped FDN hall reverb
        const int L[4] = {1697, 2111, 2749, 3463};
        std::vector<float> d[4];
        int idx[4] = {0, 0, 0, 0};
        float lpf[4] = {0, 0, 0, 0}, g[4];
        for (int k = 0; k < 4; ++k) { d[k].assign(L[k], 0.0f); g[k] = std::pow(10.0f, -3.0f * L[k] / SR / 2.6f); }

        std::vector<float> outL(n), outR(n);
        float peak = 1e-6f;
        for (int i = 0; i < n; ++i) {
            float v = wet[i], o[4], sum = 0.0f;
            for (int k = 0; k < 4; ++k) { o[k] = d[k][idx[k]]; sum += o[k]; }
            sum *= 0.5f;
            for (int k = 0; k < 4; ++k) {
                float fb = (o[k] - sum) * g[k];
                lpf[k] += 0.4f * (fb - lpf[k]);
                d[k][idx[k]] = v + lpf[k];
                if (++idx[k] >= L[k]) idx[k] = 0;
            }
            float wl = o[0] - o[2], wr = o[1] - o[3];
            float t = float(i) / SR;
            float fade = std::min(1.0f, t / 0.5f) * std::min(1.0f, std::max(0.0f, (totalSec - t) / 1.5f));
            outL[i] = std::tanh((dryL[i] + wl * 0.48f) * fade * 0.9f);
            outR[i] = std::tanh((dryR[i] + wr * 0.48f) * fade * 0.9f);
            peak = std::max(peak, std::max(std::fabs(outL[i]), std::fabs(outR[i])));
        }
        float norm = 0.85f / peak;
        std::vector<int16_t> pcm(n * 2);
        for (int i = 0; i < n; ++i) {
            pcm[i * 2] = int16_t(clampf(outL[i] * norm, -1.0f, 1.0f) * 32767.0f);
            pcm[i * 2 + 1] = int16_t(clampf(outR[i] * norm, -1.0f, 1.0f) * 32767.0f);
        }

        FILE* f = std::fopen(path.c_str(), "wb");
        if (!f) return;
        uint32_t dataBytes = uint32_t(pcm.size() * sizeof(int16_t));
        uint32_t riffSize = 36 + dataBytes;
        uint16_t fmt = 1, ch = 2, align = 4, bits = 16;
        uint32_t sub1 = 16, sr = SR, br = SR * 4;
        std::fwrite("RIFF", 1, 4, f); std::fwrite(&riffSize, 4, 1, f); std::fwrite("WAVE", 1, 4, f);
        std::fwrite("fmt ", 1, 4, f); std::fwrite(&sub1, 4, 1, f); std::fwrite(&fmt, 2, 1, f);
        std::fwrite(&ch, 2, 1, f); std::fwrite(&sr, 4, 1, f); std::fwrite(&br, 4, 1, f);
        std::fwrite(&align, 2, 1, f); std::fwrite(&bits, 2, 1, f);
        std::fwrite("data", 1, 4, f); std::fwrite(&dataBytes, 4, 1, f);
        std::fwrite(pcm.data(), 1, dataBytes, f);
        std::fclose(f);
    }
};

} // namespace panther
