/**
 * Verge — Interactive 3D Live Execution & Recovery Stage (Three.js PBR).
 *
 * Architectural three-zone telemetry sculpture synchronized in real time with /api/state:
 *  1. Left:   6-tower Execution Rail + articulated hover shuttle with trailing wake orbs
 *  2. Center: Triple-gimbal Recovery Core + geodesic cage + 5 orbital stage satellites
 *  3. Right:  Octagonal Isolation Chamber + vertical verification laser sweep + recovery bridge
 */

import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

export type CameraPreset = 'overview' | 'rail' | 'core' | 'isolation';

interface StepRecord {
  step_index: number;
  operation: string;
  ok: boolean;
  latency_ms?: number;
}

interface LiveStatePayload {
  health?: string;
  live_run?: {
    status?: string;
    steps?: StepRecord[];
  };
  active_case?: {
    status?: string;
    active_stage?: string;
    replay_proof?: { passed?: boolean };
  } | null;
}

interface StationRig {
  group: THREE.Group;
  coreMesh: THREE.Mesh;
  coreMat: THREE.MeshStandardMaterial;
  collarMat: THREE.MeshStandardMaterial;
  ringOuter: THREE.Mesh;
  ringInner: THREE.Mesh;
  haloMat: THREE.MeshBasicMaterial;
  beaconMesh: THREE.Mesh;
  beaconMat: THREE.MeshBasicMaterial;
  shockwaveMesh: THREE.Mesh;
  shockwaveMat: THREE.MeshBasicMaterial;
  baseY: number;
  targetY: number;
  targetTilt: number;
  state: 'idle' | 'pending' | 'ok' | 'error';
  x: number;
}

interface StageSatelliteRig {
  group: THREE.Group;
  crystal: THREE.Mesh;
  mat: THREE.MeshStandardMaterial;
  angle: number;
  stageKey: string;
}

const CAMERA_PRESETS: Record<CameraPreset, { pos: [number, number, number]; target: [number, number, number] }> = {
  overview: { pos: [-0.35, 5.45, 11.75], target: [-0.45, 1.18, 0.12] },
  rail: { pos: [-3.75, 3.65, 6.1], target: [-3.65, 0.95, 0.65] },
  core: { pos: [0.55, 3.85, 5.1], target: [0.55, 2.25, -1.05] },
  isolation: { pos: [4.75, 3.8, 5.85], target: [4.65, 1.25, 0.55] },
};

const STAGES = ['detect', 'analyze', 'plan', 'verify', 'apply'] as const;

const RAIL_Z = 0.68;
const RAIL_START_X = -6.3;
const RAIL_SPACING = 1.06;
const CORE_X = 0.55;
const CORE_Y = 2.38;
const CORE_Z = -1.05;
const ISO_X = 4.65;
const ISO_Z = 0.58;

const COL_IDLE = new THREE.Color(0x64748b);
const COL_STANDBY = new THREE.Color(0x94a3b8);
const COL_ORANGE = new THREE.Color(0xd94e28);
const COL_AMBER = new THREE.Color(0xf59e0b);
const COL_GREEN = new THREE.Color(0x10b981);
const COL_RED = new THREE.Color(0xef4444);
const COL_CYAN = new THREE.Color(0x38bdf8);

const _vA = new THREE.Vector3();
const _vB = new THREE.Vector3();
const _vC = new THREE.Vector3();
const _dummy = new THREE.Object3D();

function detectSoftwareWebGL(): boolean {
  try {
    const probe = document.createElement('canvas');
    const gl = probe.getContext('webgl2') || probe.getContext('webgl');
    if (!gl) return true;
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const param = ext ? ext.UNMASKED_RENDERER_WEBGL : gl.RENDERER;
    const gpu = String(gl.getParameter(param) || '');
    gl.getExtension('WEBGL_lose_context')?.loseContext();
    return /SwiftShader|llvmpipe|softpipe|Software|Basic Render/i.test(gpu);
  } catch {
    return true;
  }
}

function createArchitecturalFloorTexture(maxAnisotropy: number): THREE.CanvasTexture {
  const size = 512;
  const c = document.createElement('canvas');
  c.width = size;
  c.height = size;
  const ctx = c.getContext('2d')!;

  ctx.fillStyle = '#12151b';
  ctx.fillRect(0, 0, size, size);

  // Micro-brushed surface grain
  ctx.fillStyle = 'rgba(255,255,255,0.014)';
  for (let y = 0; y < size; y += 3) {
    ctx.fillRect(0, y, size, 1);
  }

  // Minor grid
  ctx.strokeStyle = 'rgba(148, 163, 184, 0.075)';
  ctx.lineWidth = 1;
  const step = 64;
  for (let i = 0; i <= size; i += step) {
    ctx.beginPath();
    ctx.moveTo(i + 0.5, 0);
    ctx.lineTo(i + 0.5, size);
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(0, i + 0.5);
    ctx.lineTo(size, i + 0.5);
    ctx.stroke();
  }

  // Major vermilion hairlines + intersection ticks
  ctx.strokeStyle = 'rgba(217, 78, 40, 0.16)';
  ctx.beginPath();
  ctx.moveTo(0.5, 0);
  ctx.lineTo(0.5, size);
  ctx.moveTo(0, 0.5);
  ctx.lineTo(size, 0.5);
  ctx.stroke();

  ctx.fillStyle = 'rgba(217, 78, 40, 0.28)';
  ctx.fillRect(0, 0, 5, 5);

  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.RepeatWrapping;
  tex.repeat.set(14, 14);
  tex.anisotropy = maxAnisotropy;
  return tex;
}

function createRadialReticleTexture(maxAnisotropy: number, accentHex: string): THREE.CanvasTexture {
  const size = 512;
  const c = document.createElement('canvas');
  c.width = size;
  c.height = size;
  const ctx = c.getContext('2d')!;
  const cx = size / 2;
  const cy = size / 2;

  ctx.clearRect(0, 0, size, size);

  // Outer fine circle
  ctx.strokeStyle = 'rgba(148, 163, 184, 0.28)';
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.arc(cx, cy, 224, 0, Math.PI * 2);
  ctx.stroke();

  // Mid dashed ring
  ctx.strokeStyle = accentHex;
  ctx.lineWidth = 2;
  ctx.setLineDash([12, 10]);
  ctx.beginPath();
  ctx.arc(cx, cy, 178, 0, Math.PI * 2);
  ctx.stroke();
  ctx.setLineDash([]);

  // Degree ticks
  for (let i = 0; i < 48; i++) {
    const a = (i / 48) * Math.PI * 2;
    const major = i % 6 === 0;
    const r0 = major ? 196 : 210;
    const r1 = 224;
    ctx.strokeStyle = major ? accentHex : 'rgba(148, 163, 184, 0.28)';
    ctx.lineWidth = major ? 2.5 : 1.2;
    ctx.beginPath();
    ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
    ctx.lineTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
    ctx.stroke();
  }

  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.anisotropy = maxAnisotropy;
  return tex;
}

function createSoftParticleTexture(): THREE.CanvasTexture {
  const size = 64;
  const c = document.createElement('canvas');
  c.width = size;
  c.height = size;
  const ctx = c.getContext('2d')!;
  const grad = ctx.createRadialGradient(size / 2, size / 2, 2, size / 2, size / 2, size / 2);
  grad.addColorStop(0, 'rgba(255, 255, 255, 0.95)');
  grad.addColorStop(0.4, 'rgba(255, 232, 220, 0.45)');
  grad.addColorStop(1, 'rgba(255, 255, 255, 0)');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, size, size);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

function createContactShadowTexture(): THREE.CanvasTexture {
  const size = 128;
  const c = document.createElement('canvas');
  c.width = size;
  c.height = size;
  const ctx = c.getContext('2d')!;
  const grad = ctx.createRadialGradient(size / 2, size / 2, 6, size / 2, size / 2, size / 2);
  grad.addColorStop(0, 'rgba(0,0,0,0.72)');
  grad.addColorStop(0.52, 'rgba(0,0,0,0.32)');
  grad.addColorStop(1, 'rgba(0,0,0,0)');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, size, size);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

function addContactShadow(
  parent: THREE.Object3D,
  tex: THREE.CanvasTexture,
  x: number,
  z: number,
  radius: number,
): THREE.Mesh {
  const geo = new THREE.CircleGeometry(radius, 28);
  const mat = new THREE.MeshBasicMaterial({
    map: tex,
    transparent: true,
    depthWrite: false,
    opacity: 0.78,
  });
  const m = new THREE.Mesh(geo, mat);
  m.rotation.x = -Math.PI / 2;
  m.position.set(x, 0.012, z);
  parent.add(m);
  return m;
}

export class ProcessStage3D {
  private container: HTMLElement;
  private renderer: THREE.WebGLRenderer;
  private scene: THREE.Scene;
  private camera: THREE.PerspectiveCamera;
  private controls: OrbitControls;
  private isSoftwareGl: boolean;
  private reducedMotion: boolean;
  private disposed = false;
  private frameId = 0;
  private lastTime = performance.now();
  private elapsed = 0;

  private cameraTransitioning = false;
  private targetCamPos = new THREE.Vector3(...CAMERA_PRESETS.overview.pos);
  private targetLookAt = new THREE.Vector3(...CAMERA_PRESETS.overview.target);

  // Zone 1: Execution Rail & Shuttle
  private stations: StationRig[] = [];
  private railEnergyMat!: THREE.MeshBasicMaterial;
  private railFlowNodes!: THREE.InstancedMesh;
  private shuttleGroup!: THREE.Group;
  private shuttleRingMat!: THREE.MeshStandardMaterial;
  private shuttleThrusterMat!: THREE.MeshBasicMaterial;
  private shuttleWakeOrbs: THREE.Mesh[] = [];
  private packetProgress = 0;
  private packetTargetProgress = 0;
  private prevPacketX = RAIL_START_X;

  // Zone 2: Triple-Gimbal Recovery Core
  private coreGroup!: THREE.Group;
  private coreFloorReticle!: THREE.Mesh;
  private outerGimbal!: THREE.Group;
  private midGimbal!: THREE.Group;
  private innerGimbal!: THREE.Group;
  private coreCrystalMesh!: THREE.Mesh;
  private coreCrystalMat!: THREE.MeshStandardMaterial;
  private coreCageMesh!: THREE.Mesh;
  private coreCageMat!: THREE.MeshBasicMaterial;
  private corePointLight!: THREE.PointLight;
  private stageSatellites: StageSatelliteRig[] = [];

  // Curved Diagnostic Arc & Data Packets
  private diagArcMesh: THREE.Mesh | null = null;
  private diagArcMat!: THREE.MeshBasicMaterial;
  private diagArcCurve: THREE.CatmullRomCurve3 | null = null;
  private diagArcStationIdx: number | null = null;
  private diagPulseOrbs: THREE.Mesh[] = [];

  // Conduits (Core -> Isolation & Isolation -> Rail)
  private patchConduitCurve!: THREE.CatmullRomCurve3;
  private patchConduitMat!: THREE.MeshBasicMaterial;
  private patchPulses: THREE.Mesh[] = [];
  private recoveryConduitCurve!: THREE.CatmullRomCurve3;
  private recoveryBeamMat!: THREE.MeshBasicMaterial;
  private recoveryPulses: THREE.Mesh[] = [];

  // Zone 3: Isolation Containment Chamber
  private chamberGroup!: THREE.Group;
  private chamberFloorReticle!: THREE.Mesh;
  private chamberCrownMat!: THREE.MeshStandardMaterial;
  private chamberScanPlane!: THREE.Mesh;
  private chamberScanMat!: THREE.MeshBasicMaterial;
  private chamberMiniNodes: THREE.MeshStandardMaterial[] = [];
  private chamberMiniMeshes: THREE.Mesh[] = [];
  private chamberShuttle!: THREE.Mesh;
  private chamberSweep = 0;

  // Ambient Telemetry Dust
  private ambientDust!: THREE.Points;
  private dustBaseY: Float32Array = new Float32Array(0);

  // Runtime state synced from /api/state
  private health: 'nominal' | 'fault_active' | 'recovering' = 'nominal';
  private failedStepIndex: number | null = null;
  private activeStage: string | null = null;
  private caseStatus: string | null = null;
  private replayPassed = false;
  private runStatus = 'idle';

  constructor(container: HTMLElement) {
    this.container = container;
    this.isSoftwareGl = detectSoftwareWebGL();
    this.reducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

    const width = Math.max(container.clientWidth, 320);
    const height = Math.max(container.clientHeight, 260);

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x101318);
    this.scene.fog = new THREE.FogExp2(0x101318, 0.036);

    this.camera = new THREE.PerspectiveCamera(35, width / height, 0.1, 100);
    this.camera.position.copy(this.targetCamPos);

    this.renderer = new THREE.WebGLRenderer({
      antialias: !this.isSoftwareGl,
      powerPreference: 'high-performance',
      alpha: false,
    });
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.15;
    this.renderer.setPixelRatio(this.isSoftwareGl ? 1 : Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setSize(width, height, false);
    this.renderer.shadowMap.enabled = !this.isSoftwareGl;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;

    const dom = this.renderer.domElement;
    dom.style.width = '100%';
    dom.style.height = '100%';
    dom.style.display = 'block';
    dom.setAttribute('data-testid', 'stage-3d-canvas');
    container.innerHTML = '';
    container.appendChild(dom);

    dom.addEventListener('webglcontextlost', (ev) => {
      ev.preventDefault();
      this.stopLoop();
    });
    dom.addEventListener('webglcontextrestored', () => {
      if (!this.disposed) this.startLoop();
    });

    const pmrem = new THREE.PMREMGenerator(this.renderer);
    this.scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    pmrem.dispose();

    // Three-point warm/cool studio lighting rig
    const hemi = new THREE.HemisphereLight(0xd8e8ff, 0x1a1d24, 0.85);
    this.scene.add(hemi);

    const keyLight = new THREE.DirectionalLight(0xfff0dc, 2.35);
    keyLight.position.set(6.5, 11.5, 8.5);
    if (!this.isSoftwareGl) {
      keyLight.castShadow = true;
      keyLight.shadow.mapSize.set(1024, 1024);
      keyLight.shadow.camera.left = -12;
      keyLight.shadow.camera.right = 12;
      keyLight.shadow.camera.top = 9;
      keyLight.shadow.camera.bottom = -9;
      keyLight.shadow.camera.near = 1;
      keyLight.shadow.camera.far = 32;
      keyLight.shadow.bias = -0.0005;
      keyLight.shadow.normalBias = 0.02;
    }
    this.scene.add(keyLight);

    const rimLight = new THREE.DirectionalLight(0xd94e28, 1.05);
    rimLight.position.set(-10, 5.5, -7);
    this.scene.add(rimLight);

    const coolBackRim = new THREE.DirectionalLight(0x38bdf8, 0.65);
    coolBackRim.position.set(9, 4.5, -8);
    this.scene.add(coolBackRim);

    this.controls = new OrbitControls(this.camera, dom);
    this.controls.target.copy(this.targetLookAt);
    this.controls.enablePan = false;
    this.controls.minDistance = 4.2;
    this.controls.maxDistance = 18.5;
    this.controls.minPolarAngle = 0.25;
    this.controls.maxPolarAngle = Math.PI / 2 - 0.08;
    this.controls.enableDamping = !this.isSoftwareGl;
    this.controls.dampingFactor = 0.07;
    this.controls.addEventListener('start', () => {
      this.cameraTransitioning = false;
    });
    this.controls.update();

    this.buildScene();

    if (!this.isSoftwareGl) {
      this.renderer.compile(this.scene, this.camera);
    }

    this.handleResize = this.handleResize.bind(this);
    window.addEventListener('resize', this.handleResize);

    // Observe container resize so flex/grid changes resize canvas smoothly
    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(() => this.handleResize());
      ro.observe(this.container);
    }

    this.renderer.render(this.scene, this.camera);
    this.startLoop();
  }

  private buildScene(): void {
    const maxAniso = this.renderer.capabilities.getMaxAnisotropy();
    const floorTex = createArchitecturalFloorTexture(maxAniso);
    const shadowTex = createContactShadowTexture();
    const coreReticleTex = createRadialReticleTexture(maxAniso, 'rgba(217, 78, 40, 0.42)');
    const isoReticleTex = createRadialReticleTexture(maxAniso, 'rgba(56, 189, 248, 0.38)');
    const particleTex = createSoftParticleTexture();

    // Ground plane
    const floorGeo = new THREE.CircleGeometry(32, 64);
    const floorMat = new THREE.MeshStandardMaterial({
      map: floorTex,
      color: 0xffffff,
      roughness: 0.82,
      metalness: 0.16,
    });
    const floor = new THREE.Mesh(floorGeo, floorMat);
    floor.rotation.x = -Math.PI / 2;
    floor.position.y = 0;
    floor.receiveShadow = !this.isSoftwareGl;
    this.scene.add(floor);

    // Shared calibrated PBR material palette (varied roughness & metalness)
    const matGraphite = new THREE.MeshStandardMaterial({
      color: 0x1e222a,
      roughness: 0.72,
      metalness: 0.22,
    });
    const matTitanium = new THREE.MeshPhysicalMaterial({
      color: 0xb5bcc7,
      roughness: 0.24,
      metalness: 0.9,
      clearcoat: 0.35,
      clearcoatRoughness: 0.25,
    });
    const matDarkSteel = new THREE.MeshStandardMaterial({
      color: 0x2f3642,
      roughness: 0.36,
      metalness: 0.78,
    });
    const matAlabasterCeramic = new THREE.MeshPhysicalMaterial({
      color: 0xe6e2d8,
      roughness: 0.42,
      metalness: 0.06,
      clearcoat: 0.45,
      clearcoatRoughness: 0.3,
    });
    const matCopper = new THREE.MeshPhysicalMaterial({
      color: 0xd17f4d,
      roughness: 0.22,
      metalness: 0.92,
      clearcoat: 0.3,
    });

    // ==================================================================
    // 1. EXECUTION RAIL (Left 6-Tower Precision Track + Shuttle Drone)
    // ==================================================================
    const railGroup = new THREE.Group();
    const railLen = RAIL_SPACING * 5 + 1.5;
    const railCenterX = RAIL_START_X + RAIL_SPACING * 2.5;

    // Stepped deck base + side bumper rails
    const railLower = new THREE.Mesh(new THREE.BoxGeometry(railLen + 0.3, 0.1, 1.65), matGraphite);
    railLower.position.set(railCenterX, 0.05, RAIL_Z);
    railLower.receiveShadow = !this.isSoftwareGl;
    railLower.castShadow = !this.isSoftwareGl;
    railGroup.add(railLower);

    const railUpper = new THREE.Mesh(new THREE.BoxGeometry(railLen, 0.1, 1.24), matDarkSteel);
    railUpper.position.set(railCenterX, 0.15, RAIL_Z);
    railUpper.receiveShadow = !this.isSoftwareGl;
    railGroup.add(railUpper);

    // Dual brushed titanium guide rails + illuminated central fiber channel
    const guideGeo = new THREE.CylinderGeometry(0.036, 0.036, railLen - 0.16, 12);
    guideGeo.rotateZ(Math.PI / 2);
    for (const dz of [-0.46, 0.46]) {
      const g = new THREE.Mesh(guideGeo, matTitanium);
      g.position.set(railCenterX, 0.24, RAIL_Z + dz);
      railGroup.add(g);
    }

    this.railEnergyMat = new THREE.MeshBasicMaterial({
      color: 0x38bdf8,
      transparent: true,
      opacity: 0.45,
    });
    const energyStrip = new THREE.Mesh(
      new THREE.BoxGeometry(railLen - 0.3, 0.025, 0.08),
      this.railEnergyMat,
    );
    energyStrip.position.set(railCenterX, 0.21, RAIL_Z);
    railGroup.add(energyStrip);

    // Instanced glowing energy pulses flowing along the rail channel
    const pulseGeo = new THREE.BoxGeometry(0.16, 0.038, 0.12);
    const pulseMat = new THREE.MeshBasicMaterial({
      color: 0xf4f1ea,
      transparent: true,
      opacity: 0.72,
    });
    this.railFlowNodes = new THREE.InstancedMesh(pulseGeo, pulseMat, 14);
    this.railFlowNodes.frustumCulled = false;
    railGroup.add(this.railFlowNodes);

    addContactShadow(this.scene, shadowTex, railCenterX, RAIL_Z, 4.65);

    // Shared composite geometries for the 6 sculpted processing towers
    const octPlinthGeo = new THREE.CylinderGeometry(0.42, 0.48, 0.18, 8);
    const midHousingGeo = new THREE.CylinderGeometry(0.28, 0.34, 0.28, 8);
    const ceramicColumnGeo = new THREE.CylinderGeometry(0.21, 0.24, 0.34, 16);
    const finGeo = new THREE.BoxGeometry(0.05, 0.34, 0.62);
    const statusCollarGeo = new THREE.TorusGeometry(0.25, 0.032, 10, 24);
    statusCollarGeo.rotateX(Math.PI / 2);
    const prismCoreGeo = new THREE.OctahedronGeometry(0.155, 0);
    const outerRingGeo = new THREE.TorusGeometry(0.35, 0.018, 8, 28);
    outerRingGeo.rotateX(Math.PI / 2);
    const innerRingGeo = new THREE.TorusGeometry(0.24, 0.014, 8, 24);
    const beaconGeo = new THREE.CylinderGeometry(0.055, 0.18, 2.3, 12, 1, true);
    const shockGeo = new THREE.RingGeometry(0.32, 0.44, 32);
    shockGeo.rotateX(-Math.PI / 2);

    for (let i = 0; i < 6; i++) {
      const sx = RAIL_START_X + i * RAIL_SPACING;
      const stGroup = new THREE.Group();
      stGroup.position.set(sx, 0.2, RAIL_Z);

      const plinth = new THREE.Mesh(octPlinthGeo, matDarkSteel);
      plinth.position.y = 0.09;
      plinth.castShadow = !this.isSoftwareGl;
      plinth.receiveShadow = !this.isSoftwareGl;
      stGroup.add(plinth);

      const housing = new THREE.Mesh(midHousingGeo, matTitanium);
      housing.position.y = 0.3;
      stGroup.add(housing);

      const ceramic = new THREE.Mesh(ceramicColumnGeo, matAlabasterCeramic);
      ceramic.position.y = 0.58;
      ceramic.castShadow = !this.isSoftwareGl;
      stGroup.add(ceramic);

      const fin = new THREE.Mesh(finGeo, matCopper);
      fin.position.set(0, 0.46, 0);
      stGroup.add(fin);

      const collarMat = new THREE.MeshStandardMaterial({
        color: 0x64748b,
        emissive: 0x334155,
        emissiveIntensity: 0.4,
        roughness: 0.25,
        metalness: 0.65,
      });
      const collar = new THREE.Mesh(statusCollarGeo, collarMat);
      collar.position.y = 0.74;
      stGroup.add(collar);

      const coreMat = new THREE.MeshStandardMaterial({
        color: 0x94a3b8,
        emissive: 0x475569,
        emissiveIntensity: 0.35,
        roughness: 0.16,
        metalness: 0.35,
      });
      const coreMesh = new THREE.Mesh(prismCoreGeo, coreMat);
      coreMesh.position.y = 1.04;
      stGroup.add(coreMesh);

      const haloMat = new THREE.MeshBasicMaterial({
        color: 0x94a3b8,
        transparent: true,
        opacity: 0.28,
      });
      const ringOuter = new THREE.Mesh(outerRingGeo, haloMat);
      ringOuter.position.y = 1.04;
      stGroup.add(ringOuter);

      const ringInner = new THREE.Mesh(innerRingGeo, haloMat);
      ringInner.position.y = 1.04;
      stGroup.add(ringInner);

      const beaconMat = new THREE.MeshBasicMaterial({
        color: 0xef4444,
        transparent: true,
        opacity: 0,
        side: THREE.DoubleSide,
        depthWrite: false,
      });
      const beaconMesh = new THREE.Mesh(beaconGeo, beaconMat);
      beaconMesh.position.y = 1.9;
      beaconMesh.visible = false;
      stGroup.add(beaconMesh);

      const shockwaveMat = new THREE.MeshBasicMaterial({
        color: 0xef4444,
        transparent: true,
        opacity: 0,
        depthWrite: false,
      });
      const shockwaveMesh = new THREE.Mesh(shockGeo, shockwaveMat);
      shockwaveMesh.position.y = 0.04;
      shockwaveMesh.visible = false;
      stGroup.add(shockwaveMesh);

      railGroup.add(stGroup);
      this.stations.push({
        group: stGroup,
        coreMesh,
        coreMat,
        collarMat,
        ringOuter,
        ringInner,
        haloMat,
        beaconMesh,
        beaconMat,
        shockwaveMesh,
        shockwaveMat,
        baseY: 0.2,
        targetY: 0.2,
        targetTilt: 0,
        state: 'idle',
        x: sx,
      });
    }

    // Articulated Multi-Part Workflow Shuttle Drone
    this.shuttleGroup = new THREE.Group();
    const fuselage = new THREE.Mesh(new THREE.CapsuleGeometry(0.14, 0.3, 8, 16), matTitanium);
    fuselage.rotation.z = Math.PI / 2;
    this.shuttleGroup.add(fuselage);

    const canopy = new THREE.Mesh(new THREE.SphereGeometry(0.11, 14, 12), matAlabasterCeramic);
    canopy.scale.set(1.35, 0.72, 0.85);
    canopy.position.set(0.04, 0.08, 0);
    this.shuttleGroup.add(canopy);

    const wingGeo = new THREE.BoxGeometry(0.24, 0.028, 0.56);
    const wing = new THREE.Mesh(wingGeo, matDarkSteel);
    wing.position.set(-0.04, 0, 0);
    this.shuttleGroup.add(wing);

    this.shuttleRingMat = new THREE.MeshStandardMaterial({
      color: 0xd94e28,
      emissive: 0xd94e28,
      emissiveIntensity: 1.25,
      roughness: 0.18,
      metalness: 0.35,
    });
    const sRingGeo = new THREE.TorusGeometry(0.175, 0.025, 10, 22);
    sRingGeo.rotateY(Math.PI / 2);
    const sRingL = new THREE.Mesh(sRingGeo, this.shuttleRingMat);
    sRingL.position.x = -0.11;
    const sRingR = new THREE.Mesh(sRingGeo, this.shuttleRingMat);
    sRingR.position.x = 0.11;
    this.shuttleGroup.add(sRingL, sRingR);

    const nose = new THREE.Mesh(new THREE.ConeGeometry(0.085, 0.18, 12), matCopper);
    nose.rotation.z = -Math.PI / 2;
    nose.position.x = 0.28;
    this.shuttleGroup.add(nose);

    this.shuttleThrusterMat = new THREE.MeshBasicMaterial({
      color: 0xf59e0b,
      transparent: true,
      opacity: 0.85,
    });
    const thruster = new THREE.Mesh(new THREE.ConeGeometry(0.075, 0.22, 12), this.shuttleThrusterMat);
    thruster.rotation.z = Math.PI / 2;
    thruster.position.x = -0.32;
    this.shuttleGroup.add(thruster);

    this.shuttleGroup.position.set(RAIL_START_X, 1.62, RAIL_Z);
    railGroup.add(this.shuttleGroup);

    // 5 trailing energy wake orbs behind shuttle
    for (let i = 0; i < 5; i++) {
      const wOrb = new THREE.Mesh(
        new THREE.SphereGeometry(0.048 - i * 0.006, 10, 10),
        new THREE.MeshBasicMaterial({
          color: 0xd94e28,
          transparent: true,
          opacity: 0.52 - i * 0.09,
        }),
      );
      wOrb.position.set(RAIL_START_X, 1.62, RAIL_Z);
      railGroup.add(wOrb);
      this.shuttleWakeOrbs.push(wOrb);
    }

    this.scene.add(railGroup);

    // ==================================================================
    // 2. RECOVERY CORE (Center Triple-Gimbal Gyroscope + 5 Satellites)
    // ==================================================================
    this.coreGroup = new THREE.Group();
    this.coreGroup.position.set(CORE_X, 0, CORE_Z);

    // Floor radial blueprint reticle
    const coreReticleMat = new THREE.MeshBasicMaterial({
      map: coreReticleTex,
      transparent: true,
      opacity: 0.85,
      depthWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: -1,
      polygonOffsetUnits: -1,
    });
    this.coreFloorReticle = new THREE.Mesh(new THREE.PlaneGeometry(3.8, 3.8), coreReticleMat);
    this.coreFloorReticle.rotation.x = -Math.PI / 2;
    this.coreFloorReticle.position.y = 0.025;
    this.coreGroup.add(this.coreFloorReticle);

    // Stepped pedestal + 6 vertical copper fins
    const corePlinth = new THREE.Mesh(new THREE.CylinderGeometry(1.05, 1.32, 0.2, 24), matGraphite);
    corePlinth.position.y = 0.1;
    corePlinth.receiveShadow = !this.isSoftwareGl;
    corePlinth.castShadow = !this.isSoftwareGl;
    this.coreGroup.add(corePlinth);

    const coreTier = new THREE.Mesh(new THREE.CylinderGeometry(0.68, 0.88, 0.16, 16), matDarkSteel);
    coreTier.position.y = 0.28;
    this.coreGroup.add(coreTier);

    const corePillar = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.3, 0.88, 16), matDarkSteel);
    corePillar.position.y = 0.78;
    corePillar.castShadow = !this.isSoftwareGl;
    this.coreGroup.add(corePillar);

    const coreFinGeo = new THREE.BoxGeometry(0.055, 0.65, 0.28);
    for (let i = 0; i < 6; i++) {
      const a = (i / 6) * Math.PI * 2;
      const fin = new THREE.Mesh(coreFinGeo, matCopper);
      fin.position.set(Math.cos(a) * 0.34, 0.66, Math.sin(a) * 0.34);
      fin.rotation.y = -a + Math.PI / 2;
      this.coreGroup.add(fin);
    }

    const coreCollar = new THREE.Mesh(new THREE.TorusGeometry(0.42, 0.048, 12, 28), matTitanium);
    coreCollar.rotation.x = Math.PI / 2;
    coreCollar.position.y = 1.24;
    this.coreGroup.add(coreCollar);

    addContactShadow(this.scene, shadowTex, CORE_X, CORE_Z, 2.2);

    // Triple-gimbal reactor assembly
    this.outerGimbal = new THREE.Group();
    this.outerGimbal.position.y = CORE_Y;

    const outerRing = new THREE.Mesh(new THREE.TorusGeometry(1.24, 0.058, 14, 48), matTitanium);
    outerRing.castShadow = !this.isSoftwareGl;
    this.outerGimbal.add(outerRing);

    const outerAccentRing = new THREE.Mesh(new THREE.TorusGeometry(1.32, 0.014, 8, 48), matCopper);
    this.outerGimbal.add(outerAccentRing);

    this.midGimbal = new THREE.Group();
    const midRing = new THREE.Mesh(new THREE.TorusGeometry(0.95, 0.046, 12, 40), matCopper);
    midRing.rotation.x = Math.PI / 3;
    this.midGimbal.add(midRing);

    this.innerGimbal = new THREE.Group();
    const innerRing = new THREE.Mesh(new THREE.TorusGeometry(0.7, 0.032, 10, 32), matDarkSteel);
    innerRing.rotation.y = Math.PI / 2.4;
    this.innerGimbal.add(innerRing);

    this.coreCrystalMat = new THREE.MeshStandardMaterial({
      color: 0x38bdf8,
      emissive: 0x38bdf8,
      emissiveIntensity: 0.72,
      roughness: 0.16,
      metalness: 0.55,
    });
    this.coreCrystalMesh = new THREE.Mesh(new THREE.DodecahedronGeometry(0.38, 0), this.coreCrystalMat);
    this.coreCrystalMesh.castShadow = !this.isSoftwareGl;
    this.innerGimbal.add(this.coreCrystalMesh);

    this.coreCageMat = new THREE.MeshBasicMaterial({
      color: 0xf4f1ea,
      wireframe: true,
      transparent: true,
      opacity: 0.28,
    });
    this.coreCageMesh = new THREE.Mesh(new THREE.IcosahedronGeometry(0.54, 1), this.coreCageMat);
    this.innerGimbal.add(this.coreCageMesh);

    this.corePointLight = new THREE.PointLight(0x38bdf8, 2.2, 5.5, 2);
    this.innerGimbal.add(this.corePointLight);

    this.midGimbal.add(this.innerGimbal);
    this.outerGimbal.add(this.midGimbal);

    // 5 Composite Orbital Stage Satellites (Detect -> Analyze -> Plan -> Verify -> Apply)
    const satCollarGeo = new THREE.TorusGeometry(0.16, 0.022, 8, 20);
    const satCrystalGeo = new THREE.OctahedronGeometry(0.115, 0);
    for (let i = 0; i < STAGES.length; i++) {
      const angle = (i / STAGES.length) * Math.PI * 2 - Math.PI / 2;
      const satGroup = new THREE.Group();
      satGroup.position.set(Math.cos(angle) * 1.24, Math.sin(angle) * 1.24, 0);

      const satCollar = new THREE.Mesh(satCollarGeo, matDarkSteel);
      satCollar.rotation.y = Math.PI / 4;
      satGroup.add(satCollar);

      const satMat = new THREE.MeshStandardMaterial({
        color: 0x64748b,
        emissive: 0x1e293b,
        emissiveIntensity: 0.3,
        roughness: 0.22,
        metalness: 0.5,
      });
      const satCrystal = new THREE.Mesh(satCrystalGeo, satMat);
      satGroup.add(satCrystal);

      this.outerGimbal.add(satGroup);
      this.stageSatellites.push({
        group: satGroup,
        crystal: satCrystal,
        mat: satMat,
        angle,
        stageKey: STAGES[i],
      });
    }

    this.coreGroup.add(this.outerGimbal);
    this.scene.add(this.coreGroup);

    // ==================================================================
    // 3. ISOLATION CHAMBER (Right Octagonal Containment Bay + Laser Scan)
    // ==================================================================
    this.chamberGroup = new THREE.Group();
    this.chamberGroup.position.set(ISO_X, 0, ISO_Z);

    const isoReticleMat = new THREE.MeshBasicMaterial({
      map: isoReticleTex,
      transparent: true,
      opacity: 0.78,
      depthWrite: false,
      polygonOffset: true,
      polygonOffsetFactor: -1,
      polygonOffsetUnits: -1,
    });
    this.chamberFloorReticle = new THREE.Mesh(new THREE.PlaneGeometry(4.6, 4.6), isoReticleMat);
    this.chamberFloorReticle.rotation.x = -Math.PI / 2;
    this.chamberFloorReticle.position.y = 0.025;
    this.chamberGroup.add(this.chamberFloorReticle);

    const isoBase = new THREE.Mesh(new THREE.CylinderGeometry(1.88, 2.08, 0.22, 8), matGraphite);
    isoBase.position.y = 0.11;
    isoBase.receiveShadow = !this.isSoftwareGl;
    isoBase.castShadow = !this.isSoftwareGl;
    this.chamberGroup.add(isoBase);

    const isoPlate = new THREE.Mesh(new THREE.CylinderGeometry(1.58, 1.58, 0.06, 8), matDarkSteel);
    isoPlate.position.y = 0.24;
    this.chamberGroup.add(isoPlate);

    // 4 Chamfered Structural Pylons with copper accent strips
    const pylonGeo = new THREE.BoxGeometry(0.11, 2.24, 0.14);
    const pylonTrimGeo = new THREE.BoxGeometry(0.04, 1.75, 0.16);
    for (let i = 0; i < 4; i++) {
      const a = (i * Math.PI) / 2 + Math.PI / 4;
      const pylonGroup = new THREE.Group();
      pylonGroup.position.set(Math.cos(a) * 1.54, 1.36, Math.sin(a) * 1.54);
      pylonGroup.rotation.y = -a;
      const pylon = new THREE.Mesh(pylonGeo, matTitanium);
      pylon.castShadow = !this.isSoftwareGl;
      const trim = new THREE.Mesh(pylonTrimGeo, matCopper);
      trim.position.x = -0.05;
      pylonGroup.add(pylon, trim);
      this.chamberGroup.add(pylonGroup);
    }

    this.chamberCrownMat = new THREE.MeshStandardMaterial({
      color: 0x475569,
      emissive: 0x1e293b,
      emissiveIntensity: 0.45,
      roughness: 0.26,
      metalness: 0.72,
    });
    const topCrown = new THREE.Mesh(new THREE.TorusGeometry(1.54, 0.072, 12, 8), this.chamberCrownMat);
    topCrown.rotation.x = Math.PI / 2;
    topCrown.rotation.z = Math.PI / 8;
    topCrown.position.y = 2.48;
    this.chamberGroup.add(topCrown);

    const upperTrim = new THREE.Mesh(new THREE.TorusGeometry(1.38, 0.022, 8, 8), matCopper);
    upperTrim.rotation.x = Math.PI / 2;
    upperTrim.rotation.z = Math.PI / 8;
    upperTrim.position.y = 2.58;
    this.chamberGroup.add(upperTrim);

    // Optical glass containment cylinder
    const glassMat = new THREE.MeshPhysicalMaterial({
      color: 0x93c5fd,
      roughness: 0.1,
      metalness: 0.08,
      transparent: true,
      opacity: 0.14,
      depthWrite: false,
      clearcoat: 1.0,
    });
    const shroud = new THREE.Mesh(new THREE.CylinderGeometry(1.48, 1.48, 2.16, 8, 1, true), glassMat);
    shroud.position.y = 1.36;
    shroud.renderOrder = 5;
    this.chamberGroup.add(shroud);

    // Holographic Laser Verification Scan Ring (sweeps vertically during Verify)
    this.chamberScanMat = new THREE.MeshBasicMaterial({
      color: 0x38bdf8,
      transparent: true,
      opacity: 0.0,
      side: THREE.DoubleSide,
      depthWrite: false,
    });
    this.chamberScanPlane = new THREE.Mesh(new THREE.RingGeometry(1.18, 1.46, 8), this.chamberScanMat);
    this.chamberScanPlane.rotation.x = -Math.PI / 2;
    this.chamberScanPlane.rotation.z = Math.PI / 8;
    this.chamberScanPlane.position.y = 0.6;
    this.chamberGroup.add(this.chamberScanPlane);

    // Miniature Holographic Mirror Rail inside the chamber
    const miniRail = new THREE.Mesh(new THREE.BoxGeometry(2.2, 0.08, 0.42), matTitanium);
    miniRail.position.y = 0.56;
    this.chamberGroup.add(miniRail);

    const miniNodeGeo = new THREE.OctahedronGeometry(0.125, 0);
    const miniPedestalGeo = new THREE.CylinderGeometry(0.1, 0.12, 0.16, 8);
    for (let i = 0; i < 6; i++) {
      const mx = -0.88 + i * 0.352;
      const ped = new THREE.Mesh(miniPedestalGeo, matDarkSteel);
      ped.position.set(mx, 0.68, 0);
      this.chamberGroup.add(ped);

      const mMat = new THREE.MeshStandardMaterial({
        color: 0x64748b,
        emissive: 0x1e293b,
        emissiveIntensity: 0.35,
        roughness: 0.25,
        metalness: 0.45,
      });
      const mn = new THREE.Mesh(miniNodeGeo, mMat);
      mn.position.set(mx, 0.9, 0);
      this.chamberGroup.add(mn);
      this.chamberMiniNodes.push(mMat);
      this.chamberMiniMeshes.push(mn);
    }

    this.chamberShuttle = new THREE.Mesh(
      new THREE.SphereGeometry(0.095, 14, 14),
      new THREE.MeshStandardMaterial({
        color: 0xf59e0b,
        emissive: 0xf59e0b,
        emissiveIntensity: 1.4,
        roughness: 0.12,
      }),
    );
    this.chamberShuttle.position.set(-0.88, 1.22, 0);
    this.chamberShuttle.visible = false;
    this.chamberGroup.add(this.chamberShuttle);

    addContactShadow(this.scene, shadowTex, ISO_X, ISO_Z, 2.7);
    this.scene.add(this.chamberGroup);

    // ==================================================================
    // 4. INTER-SUBSYSTEM CONDUITS & FLOWING DATA PULSES
    // ==================================================================
    this.diagArcMat = new THREE.MeshBasicMaterial({
      color: 0xd94e28,
      transparent: true,
      opacity: 0.78,
    });
    for (let i = 0; i < 4; i++) {
      const orb = new THREE.Mesh(
        new THREE.SphereGeometry(0.085, 10, 10),
        new THREE.MeshBasicMaterial({ color: 0xffb199 }),
      );
      orb.visible = false;
      this.scene.add(orb);
      this.diagPulseOrbs.push(orb);
    }

    // Core -> Isolation Conduit
    this.patchConduitCurve = new THREE.CatmullRomCurve3([
      new THREE.Vector3(CORE_X + 0.65, CORE_Y, CORE_Z + 0.25),
      new THREE.Vector3((CORE_X + ISO_X) * 0.5, 3.45, (CORE_Z + ISO_Z) * 0.5),
      new THREE.Vector3(ISO_X - 0.15, 2.38, ISO_Z),
    ]);
    this.patchConduitMat = new THREE.MeshBasicMaterial({
      color: 0xf59e0b,
      transparent: true,
      opacity: 0.22,
    });
    this.scene.add(
      new THREE.Mesh(
        new THREE.TubeGeometry(this.patchConduitCurve, 32, 0.028, 8, false),
        this.patchConduitMat,
      ),
    );
    for (let i = 0; i < 3; i++) {
      const pOrb = new THREE.Mesh(
        new THREE.OctahedronGeometry(0.11, 0),
        new THREE.MeshStandardMaterial({
          color: 0xf59e0b,
          emissive: 0xf59e0b,
          emissiveIntensity: 1.5,
          roughness: 0.15,
        }),
      );
      pOrb.visible = false;
      this.scene.add(pOrb);
      this.patchPulses.push(pOrb);
    }

    // Isolation -> Rail Recovery Bridge
    this.recoveryConduitCurve = new THREE.CatmullRomCurve3([
      new THREE.Vector3(ISO_X - 1.35, 0.38, ISO_Z + 0.8),
      new THREE.Vector3(0.4, 0.62, 2.55),
      new THREE.Vector3(railCenterX + 1.5, 0.38, RAIL_Z + 0.72),
    ]);
    this.recoveryBeamMat = new THREE.MeshBasicMaterial({
      color: 0x10b981,
      transparent: true,
      opacity: 0.2,
    });
    this.scene.add(
      new THREE.Mesh(
        new THREE.TubeGeometry(this.recoveryConduitCurve, 36, 0.03, 8, false),
        this.recoveryBeamMat,
      ),
    );
    for (let i = 0; i < 4; i++) {
      const rOrb = new THREE.Mesh(
        new THREE.SphereGeometry(0.1, 12, 12),
        new THREE.MeshStandardMaterial({
          color: 0x10b981,
          emissive: 0x10b981,
          emissiveIntensity: 1.5,
          roughness: 0.15,
        }),
      );
      rOrb.visible = false;
      this.scene.add(rOrb);
      this.recoveryPulses.push(rOrb);
    }

    // ==================================================================
    // 5. AMBIENT FLOATING TELEMETRY DUST
    // ==================================================================
    const dustCount = 84;
    const positions = new Float32Array(dustCount * 3);
    this.dustBaseY = new Float32Array(dustCount);
    for (let i = 0; i < dustCount; i++) {
      // Deterministic spread across the theater
      const px = ((i * 73.13) % 18) - 9;
      const py = 0.5 + ((i * 19.7) % 4.4);
      const pz = ((i * 41.3) % 10) - 5;
      positions[i * 3] = px;
      positions[i * 3 + 1] = py;
      positions[i * 3 + 2] = pz;
      this.dustBaseY[i] = py;
    }
    const dustGeo = new THREE.BufferGeometry();
    dustGeo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    const dustMat = new THREE.PointsMaterial({
      size: 0.095,
      map: particleTex,
      transparent: true,
      opacity: 0.34,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });
    this.ambientDust = new THREE.Points(dustGeo, dustMat);
    this.scene.add(this.ambientDust);
  }

  private ensureDiagnosticArc(stationIndex: number): void {
    if (this.diagArcStationIdx === stationIndex && this.diagArcMesh) return;
    if (this.diagArcMesh) {
      this.scene.remove(this.diagArcMesh);
      this.diagArcMesh.geometry.dispose();
      this.diagArcMesh = null;
    }
    const st = this.stations[stationIndex];
    if (!st) {
      this.diagArcStationIdx = null;
      this.diagArcCurve = null;
      return;
    }
    _vA.set(st.x, 1.32, RAIL_Z);
    _vC.set(CORE_X, CORE_Y, CORE_Z);
    _vB.set((st.x + CORE_X) * 0.5, Math.max(CORE_Y + 1.15, 3.45), (RAIL_Z + CORE_Z) * 0.5 - 0.15);

    this.diagArcCurve = new THREE.CatmullRomCurve3([_vA.clone(), _vB.clone(), _vC.clone()]);
    const geo = new THREE.TubeGeometry(this.diagArcCurve, 32, 0.036, 8, false);
    this.diagArcMesh = new THREE.Mesh(geo, this.diagArcMat);
    this.scene.add(this.diagArcMesh);
    this.diagArcStationIdx = stationIndex;
  }

  public setCameraPreset(preset: CameraPreset): void {
    const cfg = CAMERA_PRESETS[preset] || CAMERA_PRESETS.overview;
    this.targetCamPos.set(...cfg.pos);
    this.targetLookAt.set(...cfg.target);
    if (this.reducedMotion || this.isSoftwareGl) {
      this.camera.position.copy(this.targetCamPos);
      this.controls.target.copy(this.targetLookAt);
      this.controls.update();
      this.cameraTransitioning = false;
    } else {
      this.cameraTransitioning = true;
    }
  }

  public updateState(state: LiveStatePayload): void {
    const h = state.health;
    this.health = h === 'fault_active' || h === 'recovering' ? h : 'nominal';

    const run = state.live_run || {};
    this.runStatus = run.status || 'idle';
    const steps = run.steps || [];
    const byStep = new Map<number, StepRecord>();
    for (const s of steps) byStep.set(s.step_index, s);

    let failedIdx: number | null = null;
    let highestReached = 0;

    for (let i = 0; i < this.stations.length; i++) {
      const st = this.stations[i];
      const rec = byStep.get(i + 1);
      if (this.runStatus === 'idle' && steps.length === 0) {
        st.state = 'idle';
        st.targetY = st.baseY;
        st.targetTilt = 0;
      } else if (!rec) {
        st.state = 'pending';
        st.targetY = st.baseY;
        st.targetTilt = 0;
      } else if (rec.ok) {
        st.state = 'ok';
        st.targetY = st.baseY + 0.12;
        st.targetTilt = 0;
        highestReached = i;
      } else {
        st.state = 'error';
        st.targetY = st.baseY + 0.24;
        st.targetTilt = 0.14;
        failedIdx = i;
        highestReached = i;
      }
    }

    this.failedStepIndex = failedIdx;
    this.packetTargetProgress = steps.length > 0 ? highestReached : 0;

    const c = state.active_case || null;
    this.activeStage = c?.active_stage || null;
    this.caseStatus = c?.status || null;
    this.replayPassed = Boolean(c?.replay_proof?.passed);
  }

  private animateStep(dt: number): void {
    const motionScale = this.reducedMotion ? 0.15 : 1.0;
    this.elapsed += dt * motionScale;

    // Smooth camera preset interpolation
    if (this.cameraTransitioning) {
      this.camera.position.x = THREE.MathUtils.damp(this.camera.position.x, this.targetCamPos.x, 5.2, dt);
      this.camera.position.y = THREE.MathUtils.damp(this.camera.position.y, this.targetCamPos.y, 5.2, dt);
      this.camera.position.z = THREE.MathUtils.damp(this.camera.position.z, this.targetCamPos.z, 5.2, dt);
      this.controls.target.x = THREE.MathUtils.damp(this.controls.target.x, this.targetLookAt.x, 5.2, dt);
      this.controls.target.y = THREE.MathUtils.damp(this.controls.target.y, this.targetLookAt.y, 5.2, dt);
      this.controls.target.z = THREE.MathUtils.damp(this.controls.target.z, this.targetLookAt.z, 5.2, dt);
      if (this.camera.position.distanceTo(this.targetCamPos) < 0.03) {
        this.cameraTransitioning = false;
      }
    }
    if (!this.isSoftwareGl) {
      this.controls.update();
    }

    // Flowing optical rail channel pulses
    const railLen = RAIL_SPACING * 5 + 1.1;
    const flowDir = this.failedStepIndex !== null ? 0.3 : this.runStatus === 'idle' ? 0.45 : 1.45;
    for (let i = 0; i < 14; i++) {
      const t = ((i / 14) + this.elapsed * 0.16 * flowDir) % 1;
      const x = RAIL_START_X - 0.55 + t * railLen;
      _dummy.position.set(x, 0.225, RAIL_Z);
      _dummy.rotation.set(0, 0, 0);
      _dummy.scale.set(1, 1, 1);
      _dummy.updateMatrix();
      this.railFlowNodes.setMatrixAt(i, _dummy.matrix);
    }
    this.railFlowNodes.instanceMatrix.needsUpdate = true;

    this.railEnergyMat.color.lerp(
      this.failedStepIndex !== null ? COL_RED : this.runStatus === 'ok' ? COL_GREEN : COL_CYAN,
      0.1,
    );

    // 6 Sculpted Processing Towers
    for (let i = 0; i < this.stations.length; i++) {
      const st = this.stations[i];
      st.group.position.y = THREE.MathUtils.damp(st.group.position.y, st.targetY, 7, dt);
      st.group.rotation.z = THREE.MathUtils.damp(st.group.rotation.z, st.targetTilt, 7, dt);

      // Levitating crystal + counter-rotating telemetry rings
      st.coreMesh.rotation.y += dt * (st.state === 'error' ? 2.6 : 0.95) * motionScale;
      st.coreMesh.position.y = 1.04 + Math.sin(this.elapsed * 2.4 + i * 0.9) * 0.045;
      st.ringOuter.rotation.z += dt * 0.75 * motionScale;
      st.ringInner.rotation.x += dt * 1.15 * motionScale;
      st.ringInner.rotation.y -= dt * 0.85 * motionScale;

      if (st.state === 'ok') {
        st.coreMat.color.lerp(COL_GREEN, 0.15);
        st.coreMat.emissive.lerp(COL_GREEN, 0.15);
        st.coreMat.emissiveIntensity = 0.88;
        st.collarMat.color.lerp(COL_GREEN, 0.15);
        st.collarMat.emissive.lerp(COL_GREEN, 0.15);
        st.collarMat.emissiveIntensity = 0.65;
        st.haloMat.color.copy(COL_GREEN);
        st.haloMat.opacity = 0.48;
        st.beaconMesh.visible = false;
        st.shockwaveMesh.visible = false;
      } else if (st.state === 'error') {
        const pulse = 0.85 + 0.4 * Math.sin(this.elapsed * 7.2);
        st.coreMat.color.lerp(COL_RED, 0.24);
        st.coreMat.emissive.lerp(COL_RED, 0.24);
        st.coreMat.emissiveIntensity = 1.65 * pulse;
        st.collarMat.color.lerp(COL_RED, 0.24);
        st.collarMat.emissive.lerp(COL_RED, 0.24);
        st.collarMat.emissiveIntensity = 1.35 * pulse;
        st.haloMat.color.copy(COL_RED);
        st.haloMat.opacity = 0.88;
        st.beaconMesh.visible = true;
        st.beaconMat.opacity = 0.18 + 0.14 * Math.sin(this.elapsed * 6.5);

        // Expanding floor shockwave ring
        st.shockwaveMesh.visible = true;
        const sw = (this.elapsed * 0.85) % 1;
        st.shockwaveMesh.scale.setScalar(1.0 + sw * 1.85);
        st.shockwaveMat.opacity = (1 - sw) * 0.72;
      } else if (st.state === 'idle') {
        st.coreMat.color.lerp(COL_STANDBY, 0.12);
        st.coreMat.emissive.lerp(COL_CYAN, 0.08);
        st.coreMat.emissiveIntensity = 0.34 + 0.12 * Math.sin(this.elapsed * 1.8 + i * 0.7);
        st.collarMat.color.lerp(COL_IDLE, 0.12);
        st.collarMat.emissive.lerp(COL_CYAN, 0.06);
        st.collarMat.emissiveIntensity = 0.25;
        st.haloMat.color.copy(COL_CYAN);
        st.haloMat.opacity = 0.22;
        st.beaconMesh.visible = false;
        st.shockwaveMesh.visible = false;
      } else {
        st.coreMat.color.lerp(COL_IDLE, 0.14);
        st.coreMat.emissive.lerp(COL_IDLE, 0.14);
        st.coreMat.emissiveIntensity = 0.18;
        st.collarMat.color.lerp(COL_IDLE, 0.14);
        st.collarMat.emissive.lerp(COL_IDLE, 0.14);
        st.collarMat.emissiveIntensity = 0.14;
        st.haloMat.color.copy(COL_IDLE);
        st.haloMat.opacity = 0.16;
        st.beaconMesh.visible = false;
        st.shockwaveMesh.visible = false;
      }
    }

    // Shuttle Drone Kinematics + Banking + Trailing Wake Orbs
    if (this.runStatus === 'running') {
      this.packetProgress = THREE.MathUtils.damp(this.packetProgress, this.packetTargetProgress, 6.2, dt);
    } else if (this.failedStepIndex !== null) {
      this.packetProgress = THREE.MathUtils.damp(this.packetProgress, this.failedStepIndex, 8.2, dt);
    } else if (this.runStatus === 'idle') {
      // Gentle poised patrol along stations 0..5 in idle standby
      const wave = (Math.sin(this.elapsed * 0.52 - Math.PI / 2) * 0.5 + 0.5) * 5;
      this.packetProgress = THREE.MathUtils.damp(this.packetProgress, wave, 3.0, dt);
    } else {
      const wave = (Math.sin(this.elapsed * 0.72) * 0.5 + 0.5) * 5;
      this.packetProgress = THREE.MathUtils.damp(this.packetProgress, wave, 3.6, dt);
    }

    const clampedP = THREE.MathUtils.clamp(this.packetProgress, 0, 5);
    const px = RAIL_START_X + clampedP * RAIL_SPACING;
    const vx = (px - this.prevPacketX) / Math.max(dt, 0.008);
    this.prevPacketX = px;

    this.shuttleGroup.position.x = px;
    this.shuttleGroup.position.y = 1.62 + Math.sin(this.elapsed * 3.1) * 0.055;
    // Dynamic aerodynamic pitch/roll bank into velocity
    this.shuttleGroup.rotation.z = THREE.MathUtils.damp(
      this.shuttleGroup.rotation.z,
      THREE.MathUtils.clamp(-vx * 0.04, -0.22, 0.22),
      8,
      dt,
    );
    this.shuttleGroup.rotation.x = Math.sin(this.elapsed * 2.2) * 0.08;

    const shuttleCol =
      this.failedStepIndex !== null
        ? COL_RED
        : this.health === 'recovering'
          ? COL_AMBER
          : this.runStatus === 'ok'
            ? COL_GREEN
            : COL_ORANGE;
    this.shuttleRingMat.color.lerp(shuttleCol, 0.16);
    this.shuttleRingMat.emissive.lerp(shuttleCol, 0.16);
    this.shuttleThrusterMat.color.copy(shuttleCol);
    this.shuttleThrusterMat.opacity = 0.65 + 0.25 * Math.sin(this.elapsed * 14);

    // Trailing wake orbs follow shuttle smoothly
    for (let i = 0; i < this.shuttleWakeOrbs.length; i++) {
      const orb = this.shuttleWakeOrbs[i];
      const targetX = i === 0 ? px - Math.sign(vx || 1) * 0.34 : this.shuttleWakeOrbs[i - 1].position.x;
      const targetY = i === 0 ? this.shuttleGroup.position.y : this.shuttleWakeOrbs[i - 1].position.y;
      orb.position.x = THREE.MathUtils.damp(orb.position.x, targetX, 11 - i * 1.4, dt);
      orb.position.y = THREE.MathUtils.damp(orb.position.y, targetY, 11 - i * 1.4, dt);
      (orb.material as THREE.MeshBasicMaterial).color.copy(shuttleCol);
    }

    // Recovery Core Triple-Gimbal Gyroscope + Satellites
    const isCaseBusy = this.caseStatus !== null && this.caseStatus !== 'applied' && this.caseStatus !== 'rejected';
    const spinSpeed = isCaseBusy ? 1.65 : this.runStatus === 'idle' ? 0.38 : 0.55;

    this.coreFloorReticle.rotation.z -= dt * 0.12 * motionScale;
    this.outerGimbal.rotation.y += dt * spinSpeed * 0.55 * motionScale;
    this.midGimbal.rotation.x += dt * spinSpeed * 0.82 * motionScale;
    this.midGimbal.rotation.z -= dt * spinSpeed * 0.36 * motionScale;
    this.innerGimbal.rotation.y -= dt * spinSpeed * 1.15 * motionScale;
    this.coreCrystalMesh.rotation.x += dt * 0.9 * motionScale;
    this.coreCageMesh.rotation.y += dt * 0.6 * motionScale;

    const coreCol =
      this.health === 'fault_active'
        ? COL_ORANGE
        : this.health === 'recovering'
          ? COL_AMBER
          : this.runStatus === 'ok'
            ? COL_GREEN
            : COL_CYAN;
    this.coreCrystalMat.color.lerp(coreCol, 0.12);
    this.coreCrystalMat.emissive.lerp(coreCol, 0.12);
    this.coreCrystalMat.emissiveIntensity = isCaseBusy ? 1.35 : 0.72;
    this.corePointLight.color.lerp(coreCol, 0.12);
    this.corePointLight.intensity = isCaseBusy ? 3.2 : 1.9;
    this.coreCageMat.color.lerp(coreCol, 0.12);

    const activeIdx =
      this.activeStage === 'done'
        ? STAGES.length
        : this.activeStage
          ? STAGES.indexOf(this.activeStage as (typeof STAGES)[number])
          : -1;

    for (let i = 0; i < this.stageSatellites.length; i++) {
      const sat = this.stageSatellites[i];
      sat.crystal.rotation.y += dt * 1.8 * motionScale;
      if (this.caseStatus === 'applied' || (activeIdx >= 0 && i < activeIdx)) {
        sat.mat.color.lerp(COL_GREEN, 0.18);
        sat.mat.emissive.lerp(COL_GREEN, 0.18);
        sat.mat.emissiveIntensity = 1.15;
        sat.group.scale.setScalar(1.08);
      } else if (i === activeIdx) {
        sat.mat.color.lerp(COL_ORANGE, 0.22);
        sat.mat.emissive.lerp(COL_ORANGE, 0.22);
        sat.mat.emissiveIntensity = 1.75;
        sat.group.scale.setScalar(1.36 + 0.16 * Math.sin(this.elapsed * 6.5));
      } else {
        sat.mat.color.lerp(COL_IDLE, 0.12);
        sat.mat.emissive.lerp(COL_IDLE, 0.12);
        sat.mat.emissiveIntensity = 0.24;
        sat.group.scale.setScalar(0.9);
      }
    }

    // Curved Diagnostic Energy Arc + Racing Telemetry Pulses
    const showDiagArc =
      this.failedStepIndex !== null &&
      (this.activeStage === 'detect' ||
        this.activeStage === 'analyze' ||
        this.activeStage === 'plan' ||
        this.caseStatus === 'awaiting_approval');

    if (showDiagArc && this.failedStepIndex !== null) {
      this.ensureDiagnosticArc(this.failedStepIndex);
      if (this.diagArcMesh) {
        this.diagArcMesh.visible = true;
        this.diagArcMat.color.copy(this.activeStage === 'analyze' ? COL_CYAN : COL_ORANGE);
        this.diagArcMat.opacity = 0.5 + 0.3 * Math.sin(this.elapsed * 6.5);
      }
      if (this.diagArcCurve) {
        for (let i = 0; i < this.diagPulseOrbs.length; i++) {
          const orb = this.diagPulseOrbs[i];
          orb.visible = true;
          const t = ((i / this.diagPulseOrbs.length) + this.elapsed * 0.72) % 1;
          this.diagArcCurve.getPointAt(t, orb.position);
        }
      }
    } else {
      if (this.diagArcMesh) this.diagArcMesh.visible = false;
      for (const orb of this.diagPulseOrbs) orb.visible = false;
    }

    // Core -> Isolation Conduit Pulses
    const inIsolationPhase =
      this.activeStage === 'plan' ||
      this.activeStage === 'verify' ||
      this.caseStatus === 'awaiting_approval';

    this.patchConduitMat.opacity = inIsolationPhase ? 0.65 : 0.16;
    for (let i = 0; i < this.patchPulses.length; i++) {
      const pOrb = this.patchPulses[i];
      if (inIsolationPhase) {
        pOrb.visible = true;
        const t = ((i / this.patchPulses.length) + this.elapsed * 0.58) % 1;
        this.patchConduitCurve.getPointAt(t, pOrb.position);
        pOrb.rotation.y += dt * 3.5;
      } else {
        pOrb.visible = false;
      }
    }

    // Isolation Chamber + Laser Verification Sweep
    this.chamberFloorReticle.rotation.z += dt * 0.1 * motionScale;
    for (let i = 0; i < this.chamberMiniMeshes.length; i++) {
      this.chamberMiniMeshes[i].rotation.y += dt * 1.1 * motionScale;
    }

    if (this.activeStage === 'verify') {
      this.chamberCrownMat.color.lerp(COL_AMBER, 0.18);
      this.chamberCrownMat.emissive.lerp(COL_AMBER, 0.18);
      this.chamberCrownMat.emissiveIntensity = 1.25;
      this.chamberShuttle.visible = true;
      this.chamberSweep = (this.chamberSweep + dt * 1.45 * motionScale) % 1;
      this.chamberShuttle.position.x = -0.88 + this.chamberSweep * 1.76;

      // Vertical holographic laser sweep plane
      this.chamberScanMat.color.copy(COL_AMBER);
      this.chamberScanMat.opacity = 0.62;
      this.chamberScanPlane.position.y = 0.45 + (Math.sin(this.elapsed * 4.2) * 0.5 + 0.5) * 1.82;

      for (let i = 0; i < this.chamberMiniNodes.length; i++) {
        const done = this.chamberSweep >= i / 5;
        this.chamberMiniNodes[i].color.copy(done ? COL_AMBER : COL_IDLE);
        this.chamberMiniNodes[i].emissive.copy(done ? COL_AMBER : COL_IDLE);
        this.chamberMiniNodes[i].emissiveIntensity = done ? 1.1 : 0.2;
      }
    } else if (this.replayPassed && (this.caseStatus === 'awaiting_approval' || this.caseStatus === 'applied')) {
      this.chamberCrownMat.color.lerp(COL_GREEN, 0.16);
      this.chamberCrownMat.emissive.lerp(COL_GREEN, 0.16);
      this.chamberCrownMat.emissiveIntensity = 1.05;
      this.chamberShuttle.visible = false;
      this.chamberScanMat.color.copy(COL_GREEN);
      this.chamberScanMat.opacity = 0.25 + 0.12 * Math.sin(this.elapsed * 2.8);
      this.chamberScanPlane.position.y = 0.45 + (Math.sin(this.elapsed * 1.5) * 0.5 + 0.5) * 1.82;
      for (let i = 0; i < this.chamberMiniNodes.length; i++) {
        this.chamberMiniNodes[i].color.lerp(COL_GREEN, 0.16);
        this.chamberMiniNodes[i].emissive.lerp(COL_GREEN, 0.16);
        this.chamberMiniNodes[i].emissiveIntensity = 0.95;
      }
    } else {
      this.chamberCrownMat.color.lerp(COL_IDLE, 0.1);
      this.chamberCrownMat.emissive.lerp(COL_CYAN, 0.06);
      this.chamberCrownMat.emissiveIntensity = 0.28;
      this.chamberShuttle.visible = false;
      this.chamberScanMat.opacity = 0.0;
      for (let i = 0; i < this.chamberMiniNodes.length; i++) {
        this.chamberMiniNodes[i].color.lerp(COL_IDLE, 0.1);
        this.chamberMiniNodes[i].emissive.lerp(COL_IDLE, 0.1);
        this.chamberMiniNodes[i].emissiveIntensity = 0.22;
      }
    }

    // Recovery Bridge Emerald Pulses
    const showRecovery = this.health === 'recovering' || this.caseStatus === 'applied';
    this.recoveryBeamMat.opacity = showRecovery ? 0.72 : 0.16;
    for (let i = 0; i < this.recoveryPulses.length; i++) {
      const rOrb = this.recoveryPulses[i];
      if (showRecovery) {
        rOrb.visible = true;
        const t = ((i / this.recoveryPulses.length) + this.elapsed * 0.62) % 1;
        this.recoveryConduitCurve.getPointAt(t, rOrb.position);
      } else {
        rOrb.visible = false;
      }
    }

    // Subtle floating telemetry dust drift
    const posAttr = this.ambientDust.geometry.getAttribute('position') as THREE.BufferAttribute;
    for (let i = 0; i < this.dustBaseY.length; i++) {
      posAttr.setY(i, this.dustBaseY[i] + Math.sin(this.elapsed * 0.6 + i * 0.8) * 0.16);
    }
    posAttr.needsUpdate = true;
  }

  private afterDraw(cb: () => void): void {
    const gl = this.renderer.getContext() as WebGL2RenderingContext;
    if (gl && typeof gl.fenceSync === 'function') {
      const sync = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
      gl.flush();
      const poll = () => {
        if (this.disposed) return;
        const st = sync ? gl.getSyncParameter(sync, gl.SYNC_STATUS) : gl.SIGNALED;
        if (st === gl.UNSIGNALED) {
          this.frameId = window.setTimeout(poll, 5);
        } else {
          if (sync) gl.deleteSync(sync);
          this.frameId = window.setTimeout(cb, 80);
        }
      };
      this.frameId = window.setTimeout(poll, 5);
    } else {
      this.frameId = window.setTimeout(cb, 90);
    }
  }

  private startLoop(): void {
    this.lastTime = performance.now();
    const tick = () => {
      if (this.disposed) return;
      const now = performance.now();
      const dt = Math.min((now - this.lastTime) / 1000, 0.1);
      this.lastTime = now;

      this.animateStep(dt);
      this.renderer.render(this.scene, this.camera);

      if (this.isSoftwareGl) {
        this.afterDraw(tick);
      } else {
        this.frameId = requestAnimationFrame(tick);
      }
    };
    if (this.isSoftwareGl) {
      this.afterDraw(tick);
    } else {
      this.frameId = requestAnimationFrame(tick);
    }
  }

  private stopLoop(): void {
    cancelAnimationFrame(this.frameId);
    clearTimeout(this.frameId);
  }

  private handleResize(): void {
    if (this.disposed) return;
    const w = Math.max(this.container.clientWidth, 320);
    const h = Math.max(this.container.clientHeight, 260);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h, false);
  }

  public dispose(): void {
    this.disposed = true;
    this.stopLoop();
    window.removeEventListener('resize', this.handleResize);
    this.controls.dispose();
    this.renderer.dispose();
  }
}

declare global {
  interface Window {
    VergeStage3D?: {
      mount: (container: HTMLElement) => ProcessStage3D;
    };
  }
}

if (typeof window !== 'undefined') {
  window.VergeStage3D = {
    mount: (container: HTMLElement) => new ProcessStage3D(container),
  };
}
