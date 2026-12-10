// Three.js scene for the /pose6d-models.html preview: the object mesh, grasp wireframes, clicking on the mesh
// surface and on grasps. Picking works without WebGL (only drawing is skipped then), which the tests rely on.
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { OBJLoader } from "three/examples/jsm/loaders/OBJLoader.js";

export type Vec3 = [number, number, number];
export type Mat4 = number[][];
export type ViewGrasp = { key: number; T_O_G: Mat4; width_m: number; pad_offset_m?: number; color: string; opacity?: number; pickable?: boolean };

const PAD_WIDTH = 0.023, PAD_LENGTH = 0.06, FINGER = 0.012, PALM_FACE = 0.123, CLEARANCE = 0.005;

/** Line segments of the AG2F90-C in its grasp frame G (+y closing toward contact 0, +z approach).
 *  Draws the pre-grasp open jaw: pad faces at ±(width/2 + CLEARANCE), finger outer edges at ±(width/2 + CLEARANCE + FINGER). */
export function gripperSegments(width: number): number[][] {
  const segments: number[][] = [];
  const box = (lo: number[], hi: number[]) => {
    const c = [0, 1].flatMap((i) => [0, 1].flatMap((j) => [0, 1].map((k) => [i ? hi[0] : lo[0], j ? hi[1] : lo[1], k ? hi[2] : lo[2]])));
    for (const [a, b] of [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]]) segments.push(c[a], c[b]);
  };
  const half = width / 2, hx = PAD_WIDTH / 2;
  for (const sign of [1, -1]) {
    const inner = sign * (half + CLEARANCE), outer = sign * (half + CLEARANCE + FINGER);
    box([-hx, Math.min(inner, outer), -PALM_FACE], [hx, Math.max(inner, outer), PAD_LENGTH / 2]);
  }
  box([-hx, -(half + CLEARANCE + FINGER), -PALM_FACE - 0.012], [hx, half + CLEARANCE + FINGER, -PALM_FACE]);
  segments.push([0, 0, -PALM_FACE - 0.012], [0, 0, -PALM_FACE - 0.06]);
  return segments;
}

const add = (a: Vec3, b: Vec3): Vec3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
const sub = (a: Vec3, b: Vec3): Vec3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const scale = (a: Vec3, s: number): Vec3 => [a[0] * s, a[1] * s, a[2] * s];
const dot = (a: Vec3, b: Vec3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const cross = (a: Vec3, b: Vec3): Vec3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const unit = (a: Vec3): Vec3 => scale(a, 1 / Math.hypot(...a));

/** Approach for the grasp closing along p - q: the view direction made perpendicular to the closing axis, then
 *  turned `degrees` about it (z' = z cos a + x sin a with x = y × z, the turn the server applies to neighbours). */
export function approachFrom(p: Vec3, q: Vec3, view: Vec3, degrees: number): Vec3 {
  const y = unit(sub(p, q));
  let z = sub(view, scale(y, dot(view, y)));
  if (Math.hypot(...z) < 1e-6) {
    const reference: Vec3 = Math.abs(y[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
    z = sub(reference, scale(y, dot(reference, y)));
  }
  z = unit(z);
  const x = cross(y, z), a = (degrees * Math.PI) / 180;
  return unit(add(scale(z, Math.cos(a)), scale(x, Math.sin(a))));
}

function graspMatrix(T: Mat4, offset: number): THREE.Matrix4 {
  // The gripper body sits pad_offset_m back along the approach (-z of G).
  return new THREE.Matrix4().set(
    T[0][0], T[0][1], T[0][2], T[0][3] - offset * T[0][2],
    T[1][0], T[1][1], T[1][2], T[1][3] - offset * T[1][2],
    T[2][0], T[2][1], T[2][2], T[2][3] - offset * T[2][2],
    0, 0, 0, 1);
}

function disposeTree(root: THREE.Object3D) {
  root.traverse((child) => {
    const item = child as THREE.Mesh;
    item.geometry?.dispose();
    const material = item.material;
    if (Array.isArray(material)) material.forEach((m) => m.dispose());
    else material?.dispose();
  });
}

export class PreviewScene {
  readonly webgl: boolean;
  private readonly renderer?: THREE.WebGLRenderer;
  private readonly scene = new THREE.Scene();
  private readonly camera = new THREE.PerspectiveCamera(40, 16 / 9, 0.001, 10);
  private readonly controls: OrbitControls;
  private readonly graspLayer = new THREE.Group();
  private readonly overlayLayer = new THREE.Group();
  private readonly markerLayer = new THREE.Group();
  private object?: THREE.Object3D;
  private pickable: { key: number; points: THREE.Vector3[] }[] = [];
  private radius = 0.05;

  constructor(private readonly canvas: HTMLCanvasElement) {
    let renderer: THREE.WebGLRenderer | undefined;
    try { renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true }); } catch { renderer = undefined; }
    this.renderer = renderer;
    this.webgl = renderer !== undefined;
    this.scene.add(new THREE.AmbientLight(0xffffff, 0.7));
    const light = new THREE.DirectionalLight(0xffffff, 0.8);
    light.position.set(1, 1, 2);
    this.scene.add(light, this.graspLayer, this.overlayLayer, this.markerLayer);
    this.controls = new OrbitControls(this.camera, canvas);
    this.controls.addEventListener("change", () => this.render());
  }

  setMesh(meshText: string, scaleToM: number) {
    if (this.object) { this.scene.remove(this.object); disposeTree(this.object); }
    const object = new OBJLoader().parse(meshText);
    object.scale.setScalar(scaleToM);
    object.traverse((child) => {
      if ((child as THREE.Mesh).isMesh) (child as THREE.Mesh).material = new THREE.MeshStandardMaterial({ color: 0x9aa4b2, transparent: true, opacity: 0.85, side: THREE.DoubleSide });
    });
    this.scene.add(object);
    object.updateMatrixWorld(true);
    this.object = object;
    const sphere = new THREE.Box3().setFromObject(object).getBoundingSphere(new THREE.Sphere());
    this.radius = Math.max(sphere.radius, 0.02);
    this.resize();
    this.camera.position.copy(sphere.center).add(new THREE.Vector3(1, 0.8, 1.2).multiplyScalar(this.radius * 4));
    this.controls.target.copy(sphere.center);
    this.controls.update();
    this.render();
  }

  resize() {
    const width = this.canvas.clientWidth || 640, height = this.canvas.clientHeight || 480;
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.renderer?.setSize(width, height, false);
  }

  private lines(grasp: ViewGrasp): { group: THREE.LineSegments; points: THREE.Vector3[] } {
    const matrix = graspMatrix(grasp.T_O_G, grasp.pad_offset_m ?? 0);
    const local = gripperSegments(grasp.width_m).map(([x, y, z]) => new THREE.Vector3(x, y, z));
    const opacity = grasp.opacity ?? 1;
    const group = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(local),
      new THREE.LineBasicMaterial({ color: new THREE.Color(grasp.color), transparent: opacity < 1, opacity }));
    group.matrixAutoUpdate = false;
    group.matrix.copy(matrix);
    // Pick points: every segment end plus the grasp centre G (pad_offset_m ahead of the drawn body origin).
    const T = grasp.T_O_G;
    const points = local.map((point) => point.clone().applyMatrix4(matrix));
    points.push(new THREE.Vector3(T[0][3], T[1][3], T[2][3]));
    return { group, points };
  }

  private clear(layer: THREE.Group) {
    for (const child of [...layer.children]) { layer.remove(child); disposeTree(child); }
  }

  setGrasps(grasps: ViewGrasp[]) {
    this.clear(this.graspLayer);
    this.pickable = [];
    for (const grasp of grasps) {
      const { group, points } = this.lines(grasp);
      this.graspLayer.add(group);
      if (grasp.pickable !== false) this.pickable.push({ key: grasp.key, points });
    }
    this.render();
  }

  setOverlay(grasps: ViewGrasp[]) {
    this.clear(this.overlayLayer);
    for (const grasp of grasps) this.overlayLayer.add(this.lines(grasp).group);
    this.render();
  }

  setMarkers(points: Vec3[]) {
    this.clear(this.markerLayer);
    points.forEach((point, index) => {
      const marker = new THREE.Mesh(new THREE.SphereGeometry(this.radius * 0.03, 16, 12),
        new THREE.MeshBasicMaterial({ color: index === 0 ? 0xe5484d : 0x2f80ed }));
      marker.position.set(...point);
      this.markerLayer.add(marker);
    });
    this.render();
  }

  private ndc(clientX: number, clientY: number): THREE.Vector2 {
    const rect = this.canvas.getBoundingClientRect();
    return new THREE.Vector2(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
  }

  /** The mesh surface point under the pointer in the object frame O (metres), or null. */
  pickSurface(clientX: number, clientY: number): Vec3 | null {
    if (!this.object) return null;
    this.camera.updateMatrixWorld();
    const raycaster = new THREE.Raycaster();
    raycaster.setFromCamera(this.ndc(clientX, clientY), this.camera);
    const hit = raycaster.intersectObject(this.object, true)[0];
    return hit ? [hit.point.x, hit.point.y, hit.point.z] : null;
  }

  /** Key of the grasp wireframe nearest the pointer within `tolerance` pixels, or null. */
  pickGrasp(clientX: number, clientY: number, tolerance = 10): number | null {
    this.camera.updateMatrixWorld();
    const rect = this.canvas.getBoundingClientRect();
    const px = clientX - rect.left, py = clientY - rect.top;
    let best: number | null = null, bestDistance = tolerance;
    for (const item of this.pickable) {
      for (const point of item.points) {
        const p = point.clone().project(this.camera);
        if (p.z < -1 || p.z > 1) continue;
        const distance = Math.hypot(((p.x + 1) / 2) * rect.width - px, ((1 - p.y) / 2) * rect.height - py);
        if (distance < bestDistance) { bestDistance = distance; best = item.key; }
      }
    }
    return best;
  }

  /** Unit direction the camera looks along, in O. */
  viewDirection(): Vec3 {
    this.camera.updateMatrixWorld();
    const d = this.camera.getWorldDirection(new THREE.Vector3());
    return [d.x, d.y, d.z];
  }

  render() {
    this.renderer?.render(this.scene, this.camera);
  }
}
