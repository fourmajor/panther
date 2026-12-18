#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

struct float2 { float x = 0, y = 0; };
struct float3 {
    float x = 0, y = 0, z = 0;
    float3() = default;
    float3(float a) : x(a), y(a), z(a) {}
    float3(float a, float b, float c) : x(a), y(b), z(c) {}
    float3 operator+(const float3& o) const { return {x+o.x, y+o.y, z+o.z}; }
    float3 operator-(const float3& o) const { return {x-o.x, y-o.y, z-o.z}; }
    float3 operator-() const { return {-x, -y, -z}; }
    float3 operator*(float s) const { return {x*s, y*s, z*s}; }
    float3 operator*(const float3& o) const { return {x*o.x, y*o.y, z*o.z}; }
    float3 operator/(float s) const { return {x/s, y/s, z/s}; }
    float3& operator+=(const float3& o) { x+=o.x; y+=o.y; z+=o.z; return *this; }
};
inline float3 operator*(float s, const float3& v) { return v * s; }
inline float dot(const float3& a, const float3& b) { return a.x*b.x + a.y*b.y + a.z*b.z; }
inline float3 cross(const float3& a, const float3& b) {
    return {a.y*b.z - a.z*b.y, a.z*b.x - a.x*b.z, a.x*b.y - a.y*b.x};
}
inline float length(const float3& v) { return std::sqrt(std::max(0.0f, dot(v, v))); }
inline float3 normalize(const float3& v) {
    float l = length(v);
    return l > 1e-7f ? v / l : float3{0, 1, 0};
}
inline float lerp(float a, float b, float t) { return a + (b - a) * t; }
inline float3 lerp(const float3& a, const float3& b, float t) { return a * (1.0f - t) + b * t; }
inline float clampf(float x, float lo, float hi) { return std::max(lo, std::min(hi, x)); }

inline float3 rotX(float3 v, float a) {
    float c = std::cos(a), s = std::sin(a);
    return {v.x, v.y*c - v.z*s, v.y*s + v.z*c};
}
inline float3 rotY(float3 v, float a) {
    float c = std::cos(a), s = std::sin(a);
    return {v.x*c + v.z*s, v.y, -v.x*s + v.z*c};
}
inline float3 rotZ(float3 v, float a) {
    float c = std::cos(a), s = std::sin(a);
    return {v.x*c - v.y*s, v.x*s + v.y*c, v.z};
}

// Deterministic PRNG
struct RNG {
    uint64_t s;
    explicit RNG(uint64_t seed = 1337) : s(seed ? seed : 1) {}
    uint32_t u32() {
        uint64_t x = s;
        x ^= x >> 12; x ^= x << 25; x ^= x >> 27;
        s = x;
        return uint32_t((x * 2685821657736338717ULL) >> 32);
    }
    float f01() { return (u32() >> 8) * (1.0f / 16777216.0f); }
    float range(float a, float b) { return a + (b - a) * f01(); }
};

// Simple 3D hash noise for mesh displacement
inline float hash3(int x, int y, int z) {
    uint32_t h = uint32_t(x)*374761393u + uint32_t(y)*668265263u + uint32_t(z)*2147483647u;
    h = (h ^ (h >> 13)) * 1274126177u;
    return float((h ^ (h >> 16)) & 0xFFFFFFu) / 16777216.0f;
}
inline float vnoise(float3 p) {
    int ix = int(std::floor(p.x)), iy = int(std::floor(p.y)), iz = int(std::floor(p.z));
    float fx = p.x - ix, fy = p.y - iy, fz = p.z - iz;
    float ux = fx*fx*(3 - 2*fx), uy = fy*fy*(3 - 2*fy), uz = fz*fz*(3 - 2*fz);
    auto L = [](float a, float b, float t) { return a + (b - a) * t; };
    float n000 = hash3(ix,iy,iz),     n100 = hash3(ix+1,iy,iz);
    float n010 = hash3(ix,iy+1,iz),   n110 = hash3(ix+1,iy+1,iz);
    float n001 = hash3(ix,iy,iz+1),   n101 = hash3(ix+1,iy,iz+1);
    float n011 = hash3(ix,iy+1,iz+1), n111 = hash3(ix+1,iy+1,iz+1);
    return L(L(L(n000,n100,ux), L(n010,n110,ux), uy),
             L(L(n001,n101,ux), L(n011,n111,ux), uy), uz);
}
inline float fbm3(float3 p, int oct = 3) {
    float v = 0, a = 0.5f;
    for (int i = 0; i < oct; i++) { v += a * vnoise(p); p = p * 2.03f; a *= 0.5f; }
    return v;
}

// GPU-aligned vertex & triangle-material structures (matches Metal!)
struct alignas(16) Vertex {
    float px, py, pz, u;
    float nx, ny, nz, v;
};

// Material IDs for rich procedural shading in Metal
enum MatID : uint32_t {
    MAT_STONE_FLOOR   = 0,  // Wet/dry flagstones with glossy puddles
    MAT_STONE_WALL    = 1,  // Cold damp Gothic ashlar masonry
    MAT_BONE          = 2,  // Aged ivory/ash weathered bone with warm subsurface feel
    MAT_VELVET        = 3,  // Deep crimson tufted throne velvet
    MAT_BANNER        = 4,  // Torn crimson heraldic banner (UV-mapped eagle crest + weave)
    MAT_SILVER        = 5,  // Gleaming polished/tarnished silver treasure
    MAT_GOLD          = 6,  // Antique gold accents & coin mix
    MAT_IRON          = 7,  // Hammered dark wrought iron (braziers, chest bands, chains)
    MAT_WOOD          = 8,  // Charred dark oak (chest, door)
    MAT_FLAME         = 9,  // Emissive warm torch/brazier fire
    MAT_GLASS_MOON    = 10, // Emissive cold moonlit sky portal outside lancet windows
    MAT_EMBER         = 11, // Emissive floating embers
    MAT_GHOST_GLOW    = 12, // Subtle eerie pale spectral glow inside skull eye sockets / wisps
    MAT_SHADOW_VOID   = 13, // Pitch-black hollow interior of skull eye orbits & nasal cavity
    MAT_ASH_FLOOR     = 14, // Burned charred flagstones with glowing ember cracks
    MAT_HOUND_HIDE    = 15, // Obsidian charred hell-hound hide with magma cracks
    MAT_HOLY_LIGHT    = 16, // Radiant cathedral-gold holy blade & light burst
    MAT_ICE_CRYSTAL   = 17, // Glacial sapphire-cyan dragon frost crystal
    MAT_CRYSTAL_GLASS = 18, // Antique crystal goblet
    MAT_BLOOD_LIQUID  = 19, // Glossy deep ruby-crimson blood/wine
    MAT_WAX_CANDLE    = 20, // Creamy warm ivory beeswax candle
    MAT_CLOAK_DARK    = 21, // Matte dark wool/leather adventurer cloak
    MAT_UMBRAL_DRAGON = 22, // Obsidian dragon shadow-scales with violet/cyan sheen
    MAT_DAWN_SKY      = 23, // Warm golden-rose sunrise sky
    MAT_MIRROR_GOLD   = 24, // Mirror-polished antique silvered glass
};

struct MeshBuilder {
    std::vector<Vertex> verts;
    std::vector<uint32_t> indices;
    std::vector<uint32_t> triMat;

    uint32_t addVert(float3 p, float3 n, float u = 0, float v = 0) {
        uint32_t id = uint32_t(verts.size());
        verts.push_back({p.x, p.y, p.z, u, n.x, n.y, n.z, v});
        return id;
    }

    void addTri(uint32_t a, uint32_t b, uint32_t c, uint32_t mat) {
        indices.push_back(a); indices.push_back(b); indices.push_back(c);
        triMat.push_back(mat);
    }

    void addQuad(float3 p0, float3 p1, float3 p2, float3 p3, uint32_t mat,
                 float2 uv0 = {0,0}, float2 uv1 = {1,0}, float2 uv2 = {1,1}, float2 uv3 = {0,1}) {
        float3 n = normalize(cross(p1 - p0, p2 - p0));
        uint32_t i0 = addVert(p0, n, uv0.x, uv0.y);
        uint32_t i1 = addVert(p1, n, uv1.x, uv1.y);
        uint32_t i2 = addVert(p2, n, uv2.x, uv2.y);
        uint32_t i3 = addVert(p3, n, uv3.x, uv3.y);
        addTri(i0, i1, i2, mat);
        addTri(i0, i2, i3, mat);
    }

    // Beveled stone/wood/iron box centered at c with half-extents h, yaw rotation, optional noise displacement
    void addBeveledBox(float3 c, float3 h, uint32_t mat, float bevel = 0.015f, float yaw = 0.0f, float jitter = 0.0f) {
        float b = std::min({bevel, h.x * 0.35f, h.y * 0.35f, h.z * 0.35f});
        // Build via 6 faces + beveled edge strips using a 4x4x4 rounded grid (super clean normals!)
        auto X = [&](float sx, float sy, float sz) {
            float3 p{sx, sy, sz};
            if (jitter > 0.0f) {
                float3 wp = rotY(p, yaw) + c;
                float n = (fbm3(wp * 4.5f, 2) - 0.5f) * 2.0f * jitter;
                p += normalize(p) * n;
            }
            return rotY(p, yaw) + c;
        };
        // Fast clean box with chamfered top & side bevels (12 beveled quads + 6 faces)
        float x0 = -h.x, x1 = -h.x + b, x2 = h.x - b, x3 = h.x;
        float y0 = -h.y, y1 = -h.y + b, y2 = h.y - b, y3 = h.y;
        float z0 = -h.z, z1 = -h.z + b, z2 = h.z - b, z3 = h.z;
        // 6 main faces
        addQuad(X(x1,y3,z2), X(x2,y3,z2), X(x2,y3,z1), X(x1,y3,z1), mat); // top
        addQuad(X(x1,y0,z1), X(x2,y0,z1), X(x2,y0,z2), X(x1,y0,z2), mat); // bottom
        addQuad(X(x1,y1,z3), X(x2,y1,z3), X(x2,y2,z3), X(x1,y2,z3), mat); // +z
        addQuad(X(x2,y1,z0), X(x1,y1,z0), X(x1,y2,z0), X(x2,y2,z0), mat); // -z
        addQuad(X(x3,y1,z2), X(x3,y1,z1), X(x3,y2,z1), X(x3,y2,z2), mat); // +x
        addQuad(X(x0,y1,z1), X(x0,y1,z2), X(x0,y2,z2), X(x0,y2,z1), mat); // -x
        if (b > 1e-4f) {
            // 4 top bevels
            addQuad(X(x1,y2,z3), X(x2,y2,z3), X(x2,y3,z2), X(x1,y3,z2), mat);
            addQuad(X(x2,y2,z0), X(x1,y2,z0), X(x1,y3,z1), X(x2,y3,z1), mat);
            addQuad(X(x3,y2,z2), X(x3,y2,z1), X(x2,y3,z1), X(x2,y3,z2), mat);
            addQuad(X(x0,y2,z1), X(x0,y2,z2), X(x1,y3,z2), X(x1,y3,z1), mat);
            // 4 vertical edge bevels
            addQuad(X(x2,y1,z3), X(x3,y1,z2), X(x3,y2,z2), X(x2,y2,z3), mat);
            addQuad(X(x3,y1,z1), X(x2,y1,z0), X(x2,y2,z0), X(x3,y2,z1), mat);
            addQuad(X(x1,y1,z0), X(x0,y1,z1), X(x0,y2,z1), X(x1,y2,z0), mat);
            addQuad(X(x0,y1,z2), X(x1,y1,z3), X(x1,y2,z3), X(x0,y2,z2), mat);
            // 4 bottom bevels
            addQuad(X(x1,y0,z2), X(x2,y0,z2), X(x2,y1,z3), X(x1,y1,z3), mat);
            addQuad(X(x2,y0,z1), X(x1,y0,z1), X(x1,y1,z0), X(x2,y1,z0), mat);
            addQuad(X(x2,y0,z2), X(x2,y0,z1), X(x3,y1,z1), X(x3,y1,z2), mat);
            addQuad(X(x1,y0,z1), X(x1,y0,z2), X(x0,y1,z2), X(x0,y1,z1), mat);
            // 8 corner triangles
            auto triC = [&](float3 a, float3 bb, float3 cc) {
                float3 n = normalize(cross(bb - a, cc - a));
                uint32_t i0 = addVert(a, n), i1 = addVert(bb, n), i2 = addVert(cc, n);
                addTri(i0, i1, i2, mat);
            };
            triC(X(x2,y2,z3), X(x3,y2,z2), X(x2,y3,z2));
            triC(X(x3,y2,z1), X(x2,y2,z0), X(x2,y3,z1));
            triC(X(x1,y2,z0), X(x0,y2,z1), X(x1,y3,z1));
            triC(X(x0,y2,z2), X(x1,y2,z3), X(x1,y3,z2));
            triC(X(x2,y0,z2), X(x3,y1,z2), X(x2,y1,z3));
            triC(X(x2,y0,z1), X(x2,y1,z0), X(x3,y1,z1));
            triC(X(x1,y0,z1), X(x0,y1,z1), X(x1,y1,z0));
            triC(X(x1,y0,z2), X(x1,y1,z3), X(x0,y1,z2));
        }
    }

    // Lathe surface of revolution around Y axis (for goblets, chalices, columns, braziers, coins!)
    // profile: vector of {radius, y}
    void addLathe(float3 base, const std::vector<float2>& prof, int segs, uint32_t mat,
                  float tiltX = 0.0f, float tiltZ = 0.0f, float yaw = 0.0f, float fluteAmp = 0.0f, int flutes = 0) {
        int rings = int(prof.size());
        if (rings < 2) return;
        std::vector<uint32_t> grid(rings * segs);
        auto xform = [&](float3 p) {
            return rotY(rotZ(rotX(p, tiltX), tiltZ), yaw) + base;
        };
        auto xformN = [&](float3 n) {
            return normalize(rotY(rotZ(rotX(n, tiltX), tiltZ), yaw));
        };
        for (int r = 0; r < rings; r++) {
            float dr = (r + 1 < rings ? prof[r+1].x : prof[r].x) - (r > 0 ? prof[r-1].x : prof[r].x);
            float dy = (r + 1 < rings ? prof[r+1].y : prof[r].y) - (r > 0 ? prof[r-1].y : prof[r].y);
            float nl = std::sqrt(dr*dr + dy*dy);
            float nr = nl > 1e-6f ? dy / nl : 1.0f;
            float ny = nl > 1e-6f ? -dr / nl : 0.0f;
            for (int s = 0; s < segs; s++) {
                float a = float(s) / float(segs) * 6.2831853f;
                float fl = (flutes > 0) ? (1.0f + fluteAmp * std::cos(a * flutes)) : 1.0f;
                float rad = prof[r].x * fl;
                float ca = std::cos(a), sa = std::sin(a);
                float3 lp{rad * ca, prof[r].y, rad * sa};
                float3 ln{nr * ca, ny, nr * sa};
                grid[r * segs + s] = addVert(xform(lp), xformN(ln), float(s)/segs, float(r)/(rings-1));
            }
        }
        for (int r = 0; r < rings - 1; r++) {
            for (int s = 0; s < segs; s++) {
                int s1 = (s + 1) % segs;
                uint32_t a = grid[r * segs + s];
                uint32_t b = grid[r * segs + s1];
                uint32_t c = grid[(r+1) * segs + s1];
                uint32_t d = grid[(r+1) * segs + s];
                addTri(a, b, c, mat);
                addTri(a, c, d, mat);
            }
        }
    }

    // Swept tube along arbitrary 3D polyline with per-point radius (ribs, horns, bones, arch ribs, chains!)
    void addTube(const std::vector<float3>& pts, const std::vector<float>& rads, int segs, uint32_t mat,
                 bool capEnds = true, float ovalY = 1.0f, float organicNoise = 0.0f) {
        int n = int(pts.size());
        if (n < 2) return;
        std::vector<uint32_t> grid(n * segs);
        float3 prevN{0, 1, 0};
        for (int i = 0; i < n; i++) {
            float3 T = (i == 0) ? normalize(pts[1] - pts[0])
                     : (i == n - 1) ? normalize(pts[n-1] - pts[n-2])
                     : normalize(pts[i+1] - pts[i-1]);
            float3 up = (std::fabs(dot(T, prevN)) < 0.92f) ? prevN
                      : (std::fabs(T.y) < 0.9f ? float3{0,1,0} : float3{1,0,0});
            float3 B = normalize(cross(T, up));
            float3 N = normalize(cross(B, T));
            prevN = N;
            float rad = rads[i];
            for (int s = 0; s < segs; s++) {
                float a = float(s) / float(segs) * 6.2831853f;
                float ca = std::cos(a), sa = std::sin(a);
                float rj = rad;
                if (organicNoise > 0.0f) {
                    rj *= 1.0f + organicNoise * (fbm3(pts[i] * 7.0f + float3(ca, sa, float(i)*0.2f), 2) - 0.5f);
                }
                float3 dir = B * ca + N * (sa * ovalY);
                float3 p = pts[i] + dir * rj;
                float3 nrm = normalize(B * ca + N * (sa / std::max(0.2f, ovalY)));
                grid[i * segs + s] = addVert(p, nrm, float(s)/segs, float(i)/(n-1));
            }
        }
        for (int i = 0; i < n - 1; i++) {
            for (int s = 0; s < segs; s++) {
                int s1 = (s + 1) % segs;
                uint32_t a = grid[i * segs + s];
                uint32_t b = grid[i * segs + s1];
                uint32_t c = grid[(i+1) * segs + s1];
                uint32_t d = grid[(i+1) * segs + s];
                addTri(a, c, b, mat);
                addTri(a, d, c, mat);
            }
        }
        if (capEnds) {
            float3 t0 = normalize(pts[0] - pts[1]);
            uint32_t c0 = addVert(pts[0], t0);
            for (int s = 0; s < segs; s++) addTri(c0, grid[s], grid[(s+1)%segs], mat);
            float3 t1 = normalize(pts[n-1] - pts[n-2]);
            uint32_t c1 = addVert(pts[n-1], t1);
            int off = (n - 1) * segs;
            for (int s = 0; s < segs; s++) addTri(c1, grid[off + (s+1)%segs], grid[off + s], mat);
        }
    }

    // High-res sculpted gothic Skull mesh (cranium, large pitch-black eye orbits, sunken cheeks, nasal cavity, carved teeth!)
    void addSkull(float3 center, float scale, float yaw, float pitch, uint32_t boneMat, uint32_t socketGlowMat = 0, bool glowingEyes = false) {
        const int U = 48, V = 36;
        auto xform = [&](float3 p) { return rotY(rotX(p * scale, pitch), yaw) + center; };
        std::vector<float3> pts((V+1) * U);
        std::vector<bool> isCavity((V+1) * U, false);
        for (int j = 0; j <= V; j++) {
            float v = float(j) / V;
            float phi = v * 3.14159265f;
            float sp = std::sin(phi), cp = std::cos(phi);
            for (int i = 0; i < U; i++) {
                float u = float(i) / U;
                float th = u * 6.2831853f;
                float sx = sp * std::sin(th);
                float sy = cp;
                float sz = sp * std::cos(th);
                // Slightly taller domed cranium, narrower face below cheekbones
                float x = sx * 0.82f, y = sy * 1.02f, z = sz * 0.96f;
                // Narrow temples strongly for crisp skull silhouette
                if (y > -0.15f && y < 0.52f && z > -0.15f) {
                    x *= 1.0f - 0.22f * std::exp(-((y-0.14f)*(y-0.14f))/0.06f) * clampf(z + 0.35f, 0.0f, 1.0f);
                }
                // Narrow protruding upper maxilla + sharply sunken hollow cheeks below cheekbones!
                if (y < -0.10f) {
                    float low = clampf((-y - 0.10f) / 0.78f, 0.0f, 1.0f);
                    float front = clampf(z + 0.10f, 0.0f, 1.0f);
                    x *= (1.0f - 0.44f * low);
                    z += 0.24f * low * front * (1.0f - 0.45f * low);
                    y -= 0.12f * low * front;
                    // Sunken hollow cheek under zygomatic arch
                    float hollow = std::exp(-((std::fabs(x) - 0.38f)*(std::fabs(x) - 0.38f)/0.025f + (y + 0.38f)*(y + 0.38f)/0.032f));
                    x -= (x >= 0 ? 1.0f : -1.0f) * 0.12f * hollow * front;
                    z -= 0.12f * hollow * front;
                }
                // Sharp prominent zygomatic cheekbones
                if (z > 0.08f) {
                    float cxL = std::fabs(x) - 0.54f, cy = y + 0.16f;
                    float cheek = std::exp(-(cxL*cxL/0.032f + cy*cy/0.016f)) * clampf(z, 0.0f, 1.0f);
                    x += (x >= 0 ? 1.0f : -1.0f) * 0.22f * cheek;
                    z += 0.18f * cheek;
                }
                // Fierce overhanging gothic brow ridge
                if (z > 0.28f) {
                    float brow = std::exp(-((y - 0.27f)*(y - 0.27f))/0.010f) * std::exp(-(x*x)/0.34f);
                    z += 0.20f * brow;
                }
                // LARGE, DEEP PITCH-BLACK EYE ORBITS!
                if (z > 0.22f) {
                    float ex = std::fabs(x) - 0.29f, ey = y - 0.04f;
                    float r2 = ex*ex/(0.205f*0.205f) + ey*ey/(0.185f*0.185f);
                    float eye = std::exp(-r2 * 1.55f);
                    z -= 0.54f * eye;
                    if (r2 < 0.78f) isCavity[j * U + i] = true;
                }
                // SHARP DARK INVERTED-HEART NASAL APERTURE!
                if (z > 0.30f) {
                    float nx = x / (0.125f * (1.0f + 0.35f * clampf(-y - 0.18f, 0.0f, 0.25f) * 4.0f));
                    float ny = (y + 0.24f) / 0.175f;
                    float nr2 = nx*nx + ny*ny;
                    float nose = std::exp(-nr2 * 1.85f);
                    z -= 0.42f * nose;
                    if (nr2 < 0.75f) isCavity[j * U + i] = true;
                }
                float boneN = (fbm3(float3(x,y,z) * 6.0f, 2) - 0.5f) * 0.040f;
                pts[j * U + i] = xform(float3(x, y, z) + normalize(float3(x,y,z)) * boneN);
            }
        }
        std::vector<float3> nrms((V+1) * U, float3(0));
        for (int j = 0; j < V; j++) {
            for (int i = 0; i < U; i++) {
                int i1 = (i + 1) % U;
                int a = j*U+i, b = j*U+i1, c = (j+1)*U+i1, d = (j+1)*U+i;
                float3 fn1 = cross(pts[c] - pts[a], pts[b] - pts[a]);
                float3 fn2 = cross(pts[d] - pts[a], pts[c] - pts[a]);
                nrms[a]+=fn1+fn2; nrms[b]+=fn1; nrms[c]+=fn1+fn2; nrms[d]+=fn2;
            }
        }
        uint32_t baseV = uint32_t(verts.size());
        for (size_t k = 0; k < pts.size(); k++) addVert(pts[k], normalize(nrms[k]));
        for (int j = 0; j < V; j++) {
            for (int i = 0; i < U; i++) {
                int i1 = (i + 1) % U;
                int ia = j*U+i, ib = j*U+i1, ic = (j+1)*U+i1, id = (j+1)*U+i;
                addTri(baseV+ia, baseV+ic, baseV+ib, boneMat);
                addTri(baseV+ia, baseV+id, baseV+ic, boneMat);
            }
        }
        // Smooth pitch-black inner eye-orbit domes & nasal shadow cavity (zero triangle staircasing!)
        for (float sgn : {-1.0f, 1.0f}) {
            addSphere(xform({sgn * 0.28f, 0.04f, 0.56f}), 0.165f * scale, 16, 12, MAT_SHADOW_VOID, {1.05f, 0.92f, 0.65f});
        }
        addSphere(xform({0.0f, -0.23f, 0.64f}), 0.095f * scale, 12, 8, MAT_SHADOW_VOID, {0.82f, 1.35f, 0.65f});
        // Dark mouth recess + crisp grinning bone teeth row!
        addBeveledBox(xform({0.0f, -0.74f, 0.46f}), {0.30f*scale, 0.13f*scale, 0.18f*scale}, MAT_SHADOW_VOID, 0.02f*scale, yaw);
        for (int t = -3; t <= 3; t++) {
            float ta = t * 0.17f;
            float3 tp = xform({std::sin(ta)*0.31f, -0.72f, std::cos(ta)*0.65f + 0.08f});
            addBeveledBox(tp, {0.032f*scale, 0.088f*scale, 0.038f*scale}, boneMat, 0.008f*scale, yaw + ta);
        }
        if (glowingEyes) {
            for (float sgn : {-1.0f, 1.0f}) {
                float3 ep = xform({sgn * 0.28f, 0.04f, 0.705f});
                addSphere(ep, 0.032f * scale, 8, 6, socketGlowMat);
            }
        }
    }

    // Sphere mesh (for dust motes, embers, skull joints, flame cores)
    void addSphere(float3 center, float rad, int segU, int segV, uint32_t mat, float3 stretch = {1,1,1}) {
        std::vector<float2> prof;
        for (int j = 0; j <= segV; j++) {
            float phi = float(j) / segV * 3.14159265f;
            prof.push_back({std::sin(phi) * rad * stretch.x, std::cos(phi) * rad * stretch.y});
        }
        addLathe(center, prof, segU, mat);
    }
};
