// Generic styleboard renderer: draws a test scene solely from a style tokens JSON file
// (?style=<path>), showing lighting (key/fill/rim), fog, post grade, title/slug/caption
// typography and spacing, and a palette swatch strip. No story content.
import * as THREE from 'three';
import { Post } from './post.js';
import { Batch, V, archWallGeom, columnGeom, voussoirs } from './kit.js';
import { loadStyle, applyStyle } from './style.js';

const W = 1920, H = 1080;
const style = await loadStyle({ required: true });
applyStyle(style);

const C = style.colors;
const G = style.grade;
const $ = id => document.getElementById(id);

$('slug').textContent = `DIRECTION ${String(style.id || '').toUpperCase()} · STYLEBOARD`;
$('ttl').textContent = String(style.name || style.id || 'STYLE').toUpperCase();
$('sub').textContent = `EXPOSURE ${G.exposure} · BLOOM ${G.bloom} · FOG ${G.fogDensity} · GRAIN ${G.grain} · VIGNETTE ${G.vignette}`;

const swatchBox = $('swatches');
for (const [key, hex] of Object.entries(C)) {
  const card = document.createElement('div');
  card.className = 'sw';
  const chip = document.createElement('div');
  chip.className = 'sw-chip';
  chip.style.background = hex;
  const label = document.createElement('div');
  label.className = 'sw-name';
  label.textContent = key;
  const code = document.createElement('div');
  code.className = 'sw-hex';
  code.textContent = hex;
  card.append(chip, label, code);
  swatchBox.appendChild(card);
}

const canvas = document.getElementById('c');
const renderer = new THREE.WebGLRenderer({
  canvas,
  antialias: false,
  preserveDrawingBuffer: true,
  powerPreference: 'high-performance',
});
renderer.setPixelRatio(1);
renderer.setSize(W, H, false);
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFShadowMap;
renderer.toneMapping = THREE.NoToneMapping;

const post = new Post(renderer, W, H);
const scene = new THREE.Scene();
const bgColor = new THREE.Color(C.background);
const keyColor = new THREE.Color(C.key);
const fillColor = new THREE.Color(C.fill);
const rimColor = new THREE.Color(C.rim);
const fogColor = new THREE.Color(C.fog);
const accentColor = new THREE.Color(C.accent);
scene.background = bgColor;

// Subtle sky backdrop dome blended from background and fog tokens
const skyMat = new THREE.MeshBasicMaterial({ color: bgColor.clone().lerp(fogColor, 0.35), side: THREE.BackSide });
scene.add(new THREE.Mesh(new THREE.SphereGeometry(48, 24, 16), skyMat));

// Ground plane
const groundColor = bgColor.clone().lerp(fillColor, 0.32);
const groundMat = new THREE.MeshStandardMaterial({ color: groundColor, roughness: 0.9, metalness: 0.05 });
const ground = new THREE.Mesh(new THREE.PlaneGeometry(60, 60), groundMat);
ground.rotation.x = -Math.PI / 2;
ground.receiveShadow = true;
scene.add(ground);

// Generic kit.js architectural primitives (no story-specific elements)
const stoneColor = fillColor.clone().lerp(keyColor, 0.35);
const stoneMat = new THREE.MeshStandardMaterial({ color: stoneColor, roughness: 0.82, metalness: 0.08 });
const trimMat = new THREE.MeshStandardMaterial({ color: stoneColor.clone().lerp(rimColor, 0.25), roughness: 0.68, metalness: 0.16 });
const accentMat = new THREE.MeshStandardMaterial({
  color: accentColor,
  emissive: accentColor,
  emissiveIntensity: 0.45,
  roughness: 0.35,
  metalness: 0.25,
});

const batch = new Batch();
batch.add(archWallGeom(14, 7.2, 0.9, 4.4, 3.6, 0, 0), stoneMat, { pos: V(0, 0, -4.5), wuv: 2 });
voussoirs(batch, trimMat, { cx: 0, spring: 3.6, r: 2.2, depth: 1.02, n: 13, z: -4.05, seed: 7, thick: 0.36 });
batch.add(columnGeom(6.4, 0.42), trimMat, { pos: V(-4.2, 0, -1.6) });
batch.add(columnGeom(6.4, 0.42), trimMat, { pos: V(4.2, 0, -1.6) });
batch.box(stoneMat, 2.2, 0.9, 2.2, 0, 0.45, 0.2, 0.25, 2);
batch.build(scene);

// Accent hero primitive on the plinth
const orb = new THREE.Mesh(new THREE.IcosahedronGeometry(0.62, 2), accentMat);
orb.position.set(0, 1.55, 0.2);
orb.castShadow = true;
orb.receiveShadow = true;
scene.add(orb);

// Three-point lighting strictly from style tokens
const hemi = new THREE.HemisphereLight(fillColor, bgColor, 0.55);
scene.add(hemi);

const keyLight = new THREE.DirectionalLight(keyColor, 2.6);
keyLight.position.set(6.5, 9.0, 5.5);
keyLight.castShadow = true;
keyLight.shadow.mapSize.set(2048, 2048);
keyLight.shadow.camera.near = 1;
keyLight.shadow.camera.far = 30;
keyLight.shadow.camera.left = -10;
keyLight.shadow.camera.right = 10;
keyLight.shadow.camera.top = 10;
keyLight.shadow.camera.bottom = -10;
scene.add(keyLight);

const fillLight = new THREE.DirectionalLight(fillColor, 0.95);
fillLight.position.set(-7.0, 4.5, 4.0);
scene.add(fillLight);

const rimLight = new THREE.DirectionalLight(rimColor, 1.75);
rimLight.position.set(-3.0, 6.0, -9.0);
scene.add(rimLight);

const accentLight = new THREE.PointLight(accentColor, 2.2, 12, 1.6);
accentLight.position.set(0, 2.1, 0.4);
scene.add(accentLight);

const camera = new THREE.PerspectiveCamera(36, W / H, 0.1, 100);
camera.position.set(0.6, 2.6, 10.6);
camera.lookAt(0, 2.3, -1.2);
camera.updateProjectionMatrix();

const fogAmbient = [fogColor.r * 0.28, fogColor.g * 0.28, fogColor.b * 0.28];
const P = {
  scene,
  camera,
  focus: 10.2,
  aperture: 1.2,
  exposure: G.exposure,
  bloom: G.bloom,
  bloomThreshold: 0.85,
  grain: G.grain,
  vignette: G.vignette,
  fog: {
    density: G.fogDensity,
    noise: 0.55,
    scale: 0.35,
    fall: 0.12,
    base: 0,
    maxDist: 36,
    ambient: fogAmbient,
    sun: {
      dir: keyLight.position.clone().normalize(),
      col: keyColor.clone().multiplyScalar(0.35),
    },
    lights: [{ pos: accentLight.position.clone(), col: accentColor.clone().multiplyScalar(0.8) }],
  },
};

post.shot(scene, camera, P, 0, 1.0, 30);
post.final(P, 0, 1, 0, 30);
window.READY = true;
