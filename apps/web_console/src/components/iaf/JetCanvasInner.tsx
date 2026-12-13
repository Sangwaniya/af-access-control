import { useEffect, useRef } from "react";
import * as THREE from "three";

/**
 * Pure Three.js WebGL canvas rendering a low-poly compound-delta-wing
 * single-fin HAL Tejas silhouette with entry flyby, subtle mouse tilt,
 * scroll banking, particle field, and contrails.
 */
export default function JetCanvasInner() {
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    const width = container.clientWidth || window.innerWidth;
    const height = container.clientHeight || window.innerHeight;

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(42, width / Math.max(1, height), 0.1, 100);
    camera.position.set(0, 0.6, 5.2);

    const renderer = new THREE.WebGLRenderer({
      alpha: true,
      antialias: true,
      powerPreference: "low-power",
    });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    renderer.setSize(width, height);
    container.appendChild(renderer.domElement);

    const ambient = new THREE.AmbientLight(0xffffff, 0.95);
    scene.add(ambient);

    const keyLight = new THREE.DirectionalLight(0xf4f1ea, 1.4);
    keyLight.position.set(4, 6, 4);
    scene.add(keyLight);

    const rimLight = new THREE.DirectionalLight(0x5d8aa8, 0.45);
    rimLight.position.set(-4, -2, -2);
    scene.add(rimLight);

    // Subtle sky particle field
    const particleCount = 90;
    const positions = new Float32Array(particleCount * 3);
    for (let i = 0; i < particleCount; i++) {
      positions[i * 3] = ((i * 37) % 14) - 7;
      positions[i * 3 + 1] = ((i * 19) % 8) - 4;
      positions[i * 3 + 2] = -((i * 13) % 10) - 1;
    }
    const particleGeo = new THREE.BufferGeometry();
    particleGeo.setAttribute("position", new THREE.BufferAttribute(positions, 3));
    const particleMat = new THREE.PointsMaterial({
      color: 0xf4f1ea,
      size: 0.03,
      transparent: true,
      opacity: 0.35,
    });
    const particles = new THREE.Points(particleGeo, particleMat);
    scene.add(particles);

    // Aircraft group
    const jet = new THREE.Group();
    jet.scale.setScalar(0.76);

    const fuselageGeo = new THREE.CylinderGeometry(0.16, 0.24, 3.1, 10);
    const fuselageMat = new THREE.MeshStandardMaterial({
      color: 0x5d8aa8,
      metalness: 0.55,
      roughness: 0.42,
    });
    const fuselage = new THREE.Mesh(fuselageGeo, fuselageMat);
    fuselage.rotation.x = Math.PI / 2;
    jet.add(fuselage);

    const noseGeo = new THREE.ConeGeometry(0.16, 0.85, 10);
    const noseMat = new THREE.MeshStandardMaterial({
      color: 0x0e2242,
      metalness: 0.4,
      roughness: 0.5,
    });
    const nose = new THREE.Mesh(noseGeo, noseMat);
    nose.position.set(0, 0, 1.95);
    nose.rotation.x = Math.PI / 2;
    jet.add(nose);

    const canopyGeo = new THREE.SphereGeometry(0.17, 10, 8);
    const canopyMat = new THREE.MeshStandardMaterial({
      color: 0xd4af37,
      metalness: 0.75,
      roughness: 0.22,
    });
    const canopy = new THREE.Mesh(canopyGeo, canopyMat);
    canopy.position.set(0, 0.18, 0.92);
    canopy.scale.set(0.7, 0.55, 1.9);
    jet.add(canopy);

    // Tailless compound delta wing
    const wingShape = new THREE.Shape();
    wingShape.moveTo(0, 1.55);
    wingShape.lineTo(0.32, 0.55);
    wingShape.lineTo(1.55, -0.95);
    wingShape.lineTo(1.55, -1.25);
    wingShape.lineTo(0.28, -1.35);
    wingShape.lineTo(-0.28, -1.35);
    wingShape.lineTo(-1.55, -1.25);
    wingShape.lineTo(-1.55, -0.95);
    wingShape.lineTo(-0.32, 0.55);
    wingShape.closePath();
    const wingGeo = new THREE.ExtrudeGeometry(wingShape, {
      depth: 0.055,
      bevelEnabled: false,
    });
    wingGeo.rotateX(-Math.PI / 2);
    const wingMat = new THREE.MeshStandardMaterial({
      color: 0x4a7391,
      metalness: 0.5,
      roughness: 0.45,
    });
    const wing = new THREE.Mesh(wingGeo, wingMat);
    wing.position.set(0, -0.02, 0.15);
    jet.add(wing);

    // Single vertical tail fin
    const finShape = new THREE.Shape();
    finShape.moveTo(-0.35, 0);
    finShape.lineTo(-1.25, 0);
    finShape.lineTo(-1.38, 0.85);
    finShape.lineTo(-0.92, 0.85);
    finShape.closePath();
    const finGeo = new THREE.ExtrudeGeometry(finShape, {
      depth: 0.04,
      bevelEnabled: false,
    });
    finGeo.translate(0, 0, -0.02);
    const finMat = new THREE.MeshStandardMaterial({
      color: 0x00308f,
      metalness: 0.45,
      roughness: 0.45,
    });
    const fin = new THREE.Mesh(finGeo, finMat);
    fin.position.set(0, 0.14, -0.05);
    fin.rotation.y = Math.PI / 2;
    jet.add(fin);

    // Afterburner nozzle
    const nozzleGeo = new THREE.CylinderGeometry(0.18, 0.14, 0.22, 10);
    const nozzleMat = new THREE.MeshStandardMaterial({
      color: 0x1e293b,
      metalness: 0.8,
      roughness: 0.3,
    });
    const nozzle = new THREE.Mesh(nozzleGeo, nozzleMat);
    nozzle.position.set(0, 0, -1.62);
    nozzle.rotation.x = Math.PI / 2;
    jet.add(nozzle);

    // Thin wingtip contrails
    const contrailGeo = new THREE.CylinderGeometry(0.012, 0.002, 4.2, 6);
    const contrailMat = new THREE.MeshBasicMaterial({
      color: 0xf4f1ea,
      transparent: true,
      opacity: 0.28,
    });
    const leftTrail = new THREE.Mesh(contrailGeo, contrailMat);
    leftTrail.position.set(1.52, -0.02, -3.2);
    leftTrail.rotation.x = Math.PI / 2;
    jet.add(leftTrail);

    const rightTrail = new THREE.Mesh(contrailGeo, contrailMat);
    rightTrail.position.set(-1.52, -0.02, -3.2);
    rightTrail.rotation.x = Math.PI / 2;
    jet.add(rightTrail);

    scene.add(jet);

    let pointerX = 0;
    let pointerY = 0;
    function onPointerMove(e: PointerEvent) {
      pointerX = (e.clientX / Math.max(1, window.innerWidth)) * 2 - 1;
      pointerY = -(e.clientY / Math.max(1, window.innerHeight)) * 2 + 1;
    }
    window.addEventListener("pointermove", onPointerMove, { passive: true });

    function onResize() {
      if (!container) return;
      const w = container.clientWidth || window.innerWidth;
      const h = container.clientHeight || window.innerHeight;
      camera.aspect = w / Math.max(1, h);
      camera.updateProjectionMatrix();
      renderer.setSize(w, h);
    }
    window.addEventListener("resize", onResize);

    const startMs = performance.now();
    let rafId = 0;

    function animate(now: number) {
      const t = (now - startMs) / 1000;
      const flyProgress = Math.min(1, t / 1.4);
      const easedFly = 1 - Math.pow(1 - flyProgress, 3);
      const scrollRatio = Math.min(1, window.scrollY / Math.max(1, window.innerHeight));

      const targetX = THREE.MathUtils.lerp(-3.6, -1.05 - scrollRatio * 0.45, easedFly);
      const targetY =
        THREE.MathUtils.lerp(0.15, 1.42 + Math.sin(t * 0.9) * 0.07, easedFly) +
        scrollRatio * 0.35;
      const targetZ = THREE.MathUtils.lerp(-1.8, 0.0, easedFly);

      jet.position.set(targetX, targetY, targetZ);

      const mx = pointerX * 0.14;
      const my = pointerY * 0.08;
      jet.rotation.set(
        0.16 + my,
        -0.68 + mx * 0.5 + scrollRatio * 0.25,
        -0.22 - mx - scrollRatio * 0.18
      );

      renderer.render(scene, camera);
      rafId = requestAnimationFrame(animate);
    }
    rafId = requestAnimationFrame(animate);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("resize", onResize);
      renderer.dispose();
      if (renderer.domElement.parentNode === container) {
        container.removeChild(renderer.domElement);
      }
    };
  }, []);

  return <div ref={containerRef} style={{ width: "100%", height: "100%" }} />;
}
