#import <Metal/Metal.h>
#import <Foundation/Foundation.h>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <string>
#include <thread>
#include <vector>
#include "kit.hpp"

#ifndef SCENE_HEADER
#define SCENE_HEADER "example_scene.hpp"
#endif
#include SCENE_HEADER

struct alignas(16) FrameParamsCPU {
    uint32_t width;
    uint32_t height;
    uint32_t spp;
    uint32_t frameIndex;
    float time;
    float aperture;
    float focusDist;
    float fovY;
    float camPos[3]; float fxPulse;
    float camFwd[3]; float exposure;
    float camRight[3]; uint32_t lightCount;
    float camUp[3]; float fogDensity;
    float mistTint[3]; float mood;
    float mistCenter[3]; float mistIntensity;
};
static_assert(sizeof(FrameParamsCPU) == 128, "FrameParamsCPU must match Metal 128-byte layout");

struct alignas(16) DenoiseParamsCPU {
    uint32_t width;
    uint32_t height;
    int32_t stepSize;
    float sigmaColor;
    float sigmaNormal;
    float sigmaDepth;
};

static MTLPackedFloat4x3 makeIdentity4x3() {
    MTLPackedFloat4x3 m{};
    m.columns[0] = MTLPackedFloat3Make(1.0f, 0.0f, 0.0f);
    m.columns[1] = MTLPackedFloat3Make(0.0f, 1.0f, 0.0f);
    m.columns[2] = MTLPackedFloat3Make(0.0f, 0.0f, 1.0f);
    m.columns[3] = MTLPackedFloat3Make(0.0f, 0.0f, 0.0f);
    return m;
}

static void writePPM(const std::string& path, uint32_t W, uint32_t H, const void* rgb) {
    FILE* fp = std::fopen(path.c_str(), "wb");
    if (!fp) {
        std::cerr << "Failed to open PPM for write: " << path << "\n";
        return;
    }
    std::fprintf(fp, "P6\n%u %u\n255\n", W, H);
    std::fwrite(rgb, 1, size_t(W) * size_t(H) * 3, fp);
    std::fclose(fp);
}

int main(int argc, char** argv) {
    uint32_t W = 896, H = 504, SPP = 10;
    uint32_t tileRows = 28, yieldMs = 40;
    uint32_t startFrame = 0, frameCount = 240;
    float FPS = 24.0f;
    float stillTime = -1.0f;
    std::string stillOut = "";
    std::string keyframeDir = "";
    std::string shaderPath = "pathtracer.metal";

    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--width" && i+1 < argc) W = uint32_t(std::atoi(argv[++i]));
        else if (a == "--height" && i+1 < argc) H = uint32_t(std::atoi(argv[++i]));
        else if (a == "--spp" && i+1 < argc) SPP = uint32_t(std::atoi(argv[++i]));
        else if (a == "--tile-rows" && i+1 < argc) tileRows = uint32_t(std::atoi(argv[++i]));
        else if (a == "--yield-ms" && i+1 < argc) yieldMs = uint32_t(std::atoi(argv[++i]));
        else if (a == "--frames" && i+1 < argc) frameCount = uint32_t(std::atoi(argv[++i]));
        else if (a == "--start-frame" && i+1 < argc) startFrame = uint32_t(std::atoi(argv[++i]));
        else if (a == "--count" && i+1 < argc) frameCount = uint32_t(std::atoi(argv[++i]));
        else if (a == "--fps" && i+1 < argc) FPS = std::atof(argv[++i]);
        else if (a == "--still" && i+1 < argc) stillTime = std::atof(argv[++i]);
        else if (a == "--out" && i+1 < argc) stillOut = argv[++i];
        else if (a == "--keyframes" && i+1 < argc) keyframeDir = argv[++i];
        else if (a == "--shader" && i+1 < argc) shaderPath = argv[++i];
    }

    @autoreleasepool {
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        if (!device || !device.supportsRaytracing) {
            std::cerr << "Metal raytracing device unavailable.\n";
            return 1;
        }
        id<MTLCommandQueue> queue = [device newCommandQueue];

        std::ifstream sf(shaderPath);
        if (!sf) { std::cerr << "Cannot open shader: " << shaderPath << "\n"; return 1; }
        std::string srcStr((std::istreambuf_iterator<char>(sf)), std::istreambuf_iterator<char>());
        NSError* err = nil;
        MTLCompileOptions* opts = [[MTLCompileOptions alloc] init];
        opts.mathMode = MTLMathModeFast;
        id<MTLLibrary> lib = [device newLibraryWithSource:[NSString stringWithUTF8String:srcStr.c_str()]
                                                  options:opts error:&err];
        if (!lib) {
            std::cerr << "Metal shader compile error:\n" << (err ? err.localizedDescription.UTF8String : "unknown") << "\n";
            return 1;
        }
        auto makePipe = [&](const char* fn) -> id<MTLComputePipelineState> {
            id<MTLFunction> f = [lib newFunctionWithName:[NSString stringWithUTF8String:fn]];
            if (!f) { std::cerr << "Missing kernel: " << fn << "\n"; std::exit(1); }
            NSError* e = nil;
            id<MTLComputePipelineState> p = [device newComputePipelineStateWithFunction:f error:&e];
            if (!p) { std::cerr << "Pipeline err (" << fn << "): " << e.localizedDescription.UTF8String << "\n"; std::exit(1); }
            return p;
        };
        id<MTLComputePipelineState> pipePT = makePipe("kernel_pathtrace");
        id<MTLComputePipelineState> pipeAtrous = makePipe("kernel_atrous");
        id<MTLComputePipelineState> pipeBloomH = makePipe("kernel_bloom_h");
        id<MTLComputePipelineState> pipeBloomV = makePipe("kernel_bloom_v");
        id<MTLComputePipelineState> pipePost = makePipe("kernel_post");

        size_t numPix = size_t(W) * size_t(H);
        id<MTLBuffer> bufColorA = [device newBufferWithLength:numPix * 16 options:MTLResourceStorageModePrivate];
        id<MTLBuffer> bufColorB = [device newBufferWithLength:numPix * 16 options:MTLResourceStorageModePrivate];
        id<MTLBuffer> bufBloomA = [device newBufferWithLength:numPix * 16 options:MTLResourceStorageModePrivate];
        id<MTLBuffer> bufBloomB = [device newBufferWithLength:numPix * 16 options:MTLResourceStorageModePrivate];
        id<MTLBuffer> bufAlbedo = [device newBufferWithLength:numPix * 16 options:MTLResourceStorageModePrivate];
        id<MTLBuffer> bufNormDepth = [device newBufferWithLength:numPix * 16 options:MTLResourceStorageModePrivate];
        id<MTLBuffer> bufRGB = [device newBufferWithLength:numPix * 3 options:MTLResourceStorageModeShared];

        id<MTLBuffer> bufInstDesc = [device newBufferWithLength:2 * sizeof(MTLAccelerationStructureInstanceDescriptor)
                                                        options:MTLResourceStorageModeShared];
        {
            auto* inst = (MTLAccelerationStructureInstanceDescriptor*)bufInstDesc.contents;
            std::memset(inst, 0, 2 * sizeof(MTLAccelerationStructureInstanceDescriptor));
            for (int i = 0; i < 2; i++) {
                inst[i].transformationMatrix = makeIdentity4x3();
                inst[i].options = MTLAccelerationStructureInstanceOptionOpaque;
                inst[i].mask = 0xFF;
                inst[i].intersectionFunctionTableOffset = 0;
                inst[i].accelerationStructureIndex = uint32_t(i);
            }
        }

        int cachedAct = -1;
        id<MTLBuffer> bufStaticVerts = nil;
        id<MTLBuffer> bufStaticIdx = nil;
        id<MTLBuffer> bufStaticMat = nil;
        id<MTLAccelerationStructure> staticPrimAS = nil;

        auto ensureStaticAct = [&](int act) {
            if (act == cachedAct && staticPrimAS != nil) return;
            @autoreleasepool {
                auto t0 = std::chrono::steady_clock::now();
                MeshBuilder sm;
                buildActStatic(act, sm);
                if (sm.triMat.empty()) {
                    sm.addSphere({0.0f, -50.0f, 0.0f}, 0.01f, 4, 3, MAT_SHADOW_VOID);
                }

                uint32_t nv = uint32_t(sm.verts.size());
                uint32_t nt = uint32_t(sm.triMat.size());
                bufStaticVerts = [device newBufferWithBytes:sm.verts.data() length:nv * sizeof(Vertex) options:MTLResourceStorageModeShared];
                bufStaticIdx = [device newBufferWithBytes:sm.indices.data() length:sm.indices.size() * sizeof(uint32_t) options:MTLResourceStorageModeShared];
                bufStaticMat = [device newBufferWithBytes:sm.triMat.data() length:nt * sizeof(uint32_t) options:MTLResourceStorageModeShared];

                MTLAccelerationStructureTriangleGeometryDescriptor* g = [MTLAccelerationStructureTriangleGeometryDescriptor descriptor];
                g.vertexBuffer = bufStaticVerts;
                g.vertexStride = sizeof(Vertex);
                g.vertexFormat = MTLAttributeFormatFloat3;
                g.indexBuffer = bufStaticIdx;
                g.indexType = MTLIndexTypeUInt32;
                g.triangleCount = nt;
                g.opaque = YES;

                MTLPrimitiveAccelerationStructureDescriptor* d = [MTLPrimitiveAccelerationStructureDescriptor descriptor];
                d.geometryDescriptors = @[g];

                MTLAccelerationStructureSizes sz = [device accelerationStructureSizesWithDescriptor:d];
                staticPrimAS = [device newAccelerationStructureWithSize:sz.accelerationStructureSize];
                id<MTLBuffer> scratch = [device newBufferWithLength:std::max<NSUInteger>(256, sz.buildScratchBufferSize)
                                                            options:MTLResourceStorageModePrivate];

                id<MTLCommandBuffer> cb = [queue commandBuffer];
                id<MTLAccelerationStructureCommandEncoder> ae = [cb accelerationStructureCommandEncoder];
                [ae buildAccelerationStructure:staticPrimAS descriptor:d scratchBuffer:scratch scratchBufferOffset:0];
                [ae endEncoding];
                [cb commit];
                [cb waitUntilCompleted];
                cachedAct = act;
                auto t1 = std::chrono::steady_clock::now();
                double ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
                std::cerr << "[Dual-BVH] Built & cached Act " << act << " static BVH: "
                          << nv << " verts, " << nt << " tris in " << ms << " ms\n";
            }
        };

        auto renderFrame = [&](uint32_t frameIdx, float t) -> double {
            auto t0 = std::chrono::steady_clock::now();
            @autoreleasepool {
                ShotEval s = evaluateShot(t);
                ensureStaticAct(s.act);

                MeshBuilder dm;
                std::vector<LightCPU> lights;
                buildActDynamic(s.act, dm, lights, t, s.fxPulse);

                if (dm.triMat.empty()) {
                    dm.addSphere({0.0f, -50.0f, 0.0f}, 0.01f, 4, 3, MAT_SHADOW_VOID);
                }
                if (lights.empty()) {
                    lights.push_back({0.0f, 4.0f, 0.0f, 0.2f, 1.0f, 1.0f, 1.0f, 20.0f, 0,-1,0,-2.0f});
                }

                uint32_t dnv = uint32_t(dm.verts.size());
                uint32_t dnt = uint32_t(dm.triMat.size());

                id<MTLBuffer> bufDynVerts = [device newBufferWithBytes:dm.verts.data() length:dnv * sizeof(Vertex) options:MTLResourceStorageModeShared];
                id<MTLBuffer> bufDynIdx = [device newBufferWithBytes:dm.indices.data() length:dm.indices.size() * sizeof(uint32_t) options:MTLResourceStorageModeShared];
                id<MTLBuffer> bufDynMat = [device newBufferWithBytes:dm.triMat.data() length:dnt * sizeof(uint32_t) options:MTLResourceStorageModeShared];
                id<MTLBuffer> bufLights = [device newBufferWithBytes:lights.data() length:lights.size() * sizeof(LightCPU) options:MTLResourceStorageModeShared];

                MTLAccelerationStructureTriangleGeometryDescriptor* dg = [MTLAccelerationStructureTriangleGeometryDescriptor descriptor];
                dg.vertexBuffer = bufDynVerts;
                dg.vertexStride = sizeof(Vertex);
                dg.vertexFormat = MTLAttributeFormatFloat3;
                dg.indexBuffer = bufDynIdx;
                dg.indexType = MTLIndexTypeUInt32;
                dg.triangleCount = dnt;
                dg.opaque = YES;

                MTLPrimitiveAccelerationStructureDescriptor* dd = [MTLPrimitiveAccelerationStructureDescriptor descriptor];
                dd.geometryDescriptors = @[dg];
                MTLAccelerationStructureSizes dsz = [device accelerationStructureSizesWithDescriptor:dd];
                id<MTLAccelerationStructure> dynPrimAS = [device newAccelerationStructureWithSize:dsz.accelerationStructureSize];
                id<MTLBuffer> dynScratch = [device newBufferWithLength:std::max<NSUInteger>(256, dsz.buildScratchBufferSize)
                                                               options:MTLResourceStorageModePrivate];

                MTLInstanceAccelerationStructureDescriptor* idesc = [MTLInstanceAccelerationStructureDescriptor descriptor];
                idesc.instanceDescriptorBuffer = bufInstDesc;
                idesc.instanceCount = 2;
                idesc.instancedAccelerationStructures = @[staticPrimAS, dynPrimAS];
                MTLAccelerationStructureSizes isz = [device accelerationStructureSizesWithDescriptor:idesc];
                id<MTLAccelerationStructure> instAS = [device newAccelerationStructureWithSize:isz.accelerationStructureSize];
                id<MTLBuffer> instScratch = [device newBufferWithLength:std::max<NSUInteger>(256, isz.buildScratchBufferSize)
                                                                options:MTLResourceStorageModePrivate];

                float3 fwd = normalize(s.camTarget - s.camPos);
                float3 right = normalize(cross(fwd, {0, 1, 0}));
                float3 up = cross(right, fwd);

                FrameParamsCPU fp{};
                fp.width = W; fp.height = H; fp.spp = SPP; fp.frameIndex = frameIdx;
                fp.time = t; fp.aperture = s.aperture; fp.focusDist = s.focusDist;
                fp.fovY = s.fovDeg * 3.14159265f / 180.0f;
                fp.camPos[0] = s.camPos.x; fp.camPos[1] = s.camPos.y; fp.camPos[2] = s.camPos.z; fp.fxPulse = s.fxPulse;
                fp.camFwd[0] = fwd.x; fp.camFwd[1] = fwd.y; fp.camFwd[2] = fwd.z; fp.exposure = s.exposure;
                fp.camRight[0] = right.x; fp.camRight[1] = right.y; fp.camRight[2] = right.z; fp.lightCount = uint32_t(lights.size());
                fp.camUp[0] = up.x; fp.camUp[1] = up.y; fp.camUp[2] = up.z; fp.fogDensity = s.fogDensity;
                fp.mistTint[0] = s.mistTint.x; fp.mistTint[1] = s.mistTint.y; fp.mistTint[2] = s.mistTint.z; fp.mood = s.mood;
                fp.mistCenter[0] = s.mistCenter.x; fp.mistCenter[1] = s.mistCenter.y; fp.mistCenter[2] = s.mistCenter.z; fp.mistIntensity = s.mistIntensity;

                {
                    id<MTLCommandBuffer> cbBVH = [queue commandBuffer];
                    id<MTLAccelerationStructureCommandEncoder> ae = [cbBVH accelerationStructureCommandEncoder];
                    [ae buildAccelerationStructure:dynPrimAS descriptor:dd scratchBuffer:dynScratch scratchBufferOffset:0];
                    [ae buildAccelerationStructure:instAS descriptor:idesc scratchBuffer:instScratch scratchBufferOffset:0];
                    [ae endEncoding];
                    [cbBVH commit];
                    [cbBVH waitUntilCompleted];
                }

                MTLSize tg = MTLSizeMake(16, 16, 1);
                MTLSize grid = MTLSizeMake(W, H, 1);

                uint32_t stepRows = (tileRows > 0 && tileRows < H) ? tileRows : H;
                for (uint32_t y0 = 0; y0 < H; y0 += stepRows) {
                    uint32_t rows = std::min(stepRows, H - y0);
                    id<MTLCommandBuffer> cbTile = [queue commandBuffer];
                    id<MTLComputeCommandEncoder> ce = [cbTile computeCommandEncoder];
                    [ce setComputePipelineState:pipePT];
                    [ce setBytes:&fp length:sizeof(fp) atIndex:0];
                    [ce setBuffer:bufStaticVerts offset:0 atIndex:1];
                    [ce setBuffer:bufStaticIdx offset:0 atIndex:2];
                    [ce setBuffer:bufStaticMat offset:0 atIndex:3];
                    [ce setBuffer:bufDynVerts offset:0 atIndex:4];
                    [ce setBuffer:bufDynIdx offset:0 atIndex:5];
                    [ce setBuffer:bufDynMat offset:0 atIndex:6];
                    [ce setBuffer:bufLights offset:0 atIndex:7];
                    [ce setAccelerationStructure:instAS atBufferIndex:8];
                    [ce useResource:staticPrimAS usage:MTLResourceUsageRead];
                    [ce useResource:dynPrimAS usage:MTLResourceUsageRead];
                    [ce setBuffer:bufColorA offset:0 atIndex:9];
                    [ce setBuffer:bufAlbedo offset:0 atIndex:10];
                    [ce setBuffer:bufNormDepth offset:0 atIndex:11];
                    [ce setBytes:&y0 length:sizeof(y0) atIndex:12];
                    [ce dispatchThreads:MTLSizeMake(W, rows, 1) threadsPerThreadgroup:tg];
                    [ce endEncoding];
                    [cbTile commit];
                    [cbTile waitUntilCompleted];
                    if (cbTile.error) {
                        std::cerr << "Metal tile error at t=" << t << ": "
                                  << cbTile.error.localizedDescription.UTF8String << "\n";
                        std::exit(1);
                    }
                    if (yieldMs > 0) {
                        std::this_thread::sleep_for(std::chrono::milliseconds(yieldMs));
                    }
                }

                id<MTLCommandBuffer> cb = [queue commandBuffer];

                id<MTLBuffer> curIn = bufColorA;
                id<MTLBuffer> curOut = bufColorB;
                int steps[5] = {1, 2, 4, 8, 16};
                float sigC[5] = {1.10f, 0.72f, 0.48f, 0.32f, 0.22f};
                for (int p = 0; p < 5; p++) {
                    DenoiseParamsCPU dp{W, H, steps[p], sigC[p], 0.14f, 0.14f};
                    id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
                    [ce setComputePipelineState:pipeAtrous];
                    [ce setBytes:&dp length:sizeof(dp) atIndex:0];
                    [ce setBuffer:curIn offset:0 atIndex:1];
                    [ce setBuffer:bufAlbedo offset:0 atIndex:2];
                    [ce setBuffer:bufNormDepth offset:0 atIndex:3];
                    [ce setBuffer:curOut offset:0 atIndex:4];
                    [ce dispatchThreads:grid threadsPerThreadgroup:tg];
                    [ce endEncoding];
                    std::swap(curIn, curOut);
                }

                {
                    id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
                    [ce setComputePipelineState:pipeBloomH];
                    [ce setBytes:&fp length:sizeof(fp) atIndex:0];
                    [ce setBuffer:curIn offset:0 atIndex:1];
                    [ce setBuffer:bufBloomA offset:0 atIndex:2];
                    [ce dispatchThreads:grid threadsPerThreadgroup:tg];
                    [ce endEncoding];
                }
                {
                    id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
                    [ce setComputePipelineState:pipeBloomV];
                    [ce setBytes:&fp length:sizeof(fp) atIndex:0];
                    [ce setBuffer:bufBloomA offset:0 atIndex:1];
                    [ce setBuffer:bufBloomB offset:0 atIndex:2];
                    [ce dispatchThreads:grid threadsPerThreadgroup:tg];
                    [ce endEncoding];
                }

                {
                    id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
                    [ce setComputePipelineState:pipePost];
                    [ce setBytes:&fp length:sizeof(fp) atIndex:0];
                    [ce setBuffer:curIn offset:0 atIndex:1];
                    [ce setBuffer:bufBloomB offset:0 atIndex:2];
                    [ce setBuffer:bufRGB offset:0 atIndex:3];
                    [ce dispatchThreads:grid threadsPerThreadgroup:tg];
                    [ce endEncoding];
                }

                [cb commit];
                [cb waitUntilCompleted];
                if (cb.error) {
                    std::cerr << "Metal command buffer error at t=" << t << ": "
                              << cb.error.localizedDescription.UTF8String << "\n";
                    std::exit(1);
                }
            }
            auto t1 = std::chrono::steady_clock::now();
            return std::chrono::duration<double>(t1 - t0).count();
        };

        if (!keyframeDir.empty()) {
            auto kfs = sessionKeyframes();
            double totalSec = 0.0;
            for (size_t i = 0; i < kfs.size(); i++) {
                double dt = renderFrame(uint32_t(i * 100), kfs[i].time);
                totalSec += dt;
                std::string path = keyframeDir + "/" + kfs[i].name + ".ppm";
                writePPM(path, W, H, bufRGB.contents);
                std::cerr << "[KF " << (i+1) << "/" << kfs.size() << "] " << kfs[i].name
                          << " (t=" << kfs[i].time << "s) rendered in " << dt << " s\n";
            }
            std::cerr << "[KF Suite] Done! Avg " << (kfs.empty() ? 0.0 : totalSec / kfs.size())
                      << " s/frame (" << totalSec << " s total)\n";
            return 0;
        }

        if (stillTime >= 0.0f) {
            double dt = renderFrame(0, stillTime);
            std::string path = stillOut.empty() ? "still.ppm" : stillOut;
            writePPM(path, W, H, bufRGB.contents);
            std::cerr << "[Metal PT] Wrote " << path << " (" << W << "x" << H << " @ " << SPP
                      << " spp) in " << dt << " s\n";
            return 0;
        }

        double sumDt = 0.0;
        for (uint32_t i = 0; i < frameCount; i++) {
            uint32_t f = startFrame + i;
            float t = (float(f) + 0.5f) / FPS;
            double dt = renderFrame(f, t);
            sumDt += dt;
            std::fwrite(bufRGB.contents, 1, numPix * 3, stdout);
            if (((i + 1) % 24) == 0 || i + 1 == frameCount) {
                double avg = sumDt / double(i + 1);
                double rem = avg * double(frameCount - (i + 1));
                std::cerr << "[Metal PT] Frame " << (i + 1) << "/" << frameCount
                          << " (global " << f << ", t=" << t << "s) | "
                          << avg << " s/f | ETA " << (rem / 60.0) << " min\n";
            }
        }
        std::fflush(stdout);
    }
    return 0;
}
