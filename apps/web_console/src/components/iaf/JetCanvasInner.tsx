import { useMemo, useRef } from "react";
import { Canvas, useFrame } from "@react-three/fiber";
import * as THREE from "three";

function TejasModel() {
  const groupRef = useRef<THREE.Group>(null);
  const startTimeRef = useRef<number | null>(null);

  const deltaWingGeo = useMemo(() => {
    const shape = new THREE.Shape();
    // Tailless compound delta wing silhouette
    shape.moveTo(0, 1.55);
    shape.lineTo(0.32, 0.55);
    shape.lineTo(1.55, -0.95);
    shape.lineTo(1.55, -1.25);
    shape.lineTo(0.28, -1.35);
    shape.lineTo(-0.28, -1.35);
    shape.lineTo(-1.55, -1.25);
    shape.lineTo(-1.55, -0.95);
    shape.lineTo(-0.32, 0.55);
    shape.closePath();
    const geo = new THREE.ExtrudeGeometry(shape, {
      depth: 0.055,
      bevelEnabled: false,
    });
    geo.rotateX(-Math.PI / 2);
    return geo;
  }, []);

  const tailFinGeo = useMemo(() => {
    const shape = new THREE.Shape();
    shape.moveTo(-0.35, 0);
    shape.lineTo(-1.25, 0);
    shape.lineTo(-1.38, 0.85);
    shape.lineTo(-0.92, 0.85);
    shape.closePath();
    const geo = new THREE.ExtrudeGeometry(shape, {
      depth: 0.04,
      bevelEnabled: false,
    });
    geo.translate(0, 0, -0.02);
    return geo;
  }, []);

  useFrame((state) => {
    const g = groupRef.current;
    if (!g) return;
    if (startTimeRef.current === null) {
      startTimeRef.current = state.clock.elapsedTime;
    }
    const t = state.clock.elapsedTime - startTimeRef.current;

    // Short 1.4s entry flyby from lower-left, then gentle idle + mouse tilt
    const flyProgress = Math.min(1, t / 1.4);
    const easedFly = 1 - Math.pow(1 - flyProgress, 3);
    const scrollRatio =
      typeof window !== "undefined"
        ? Math.min(1, window.scrollY / Math.max(1, window.innerHeight))
        : 0;

    const targetX = THREE.MathUtils.lerp(-3.5, 1.15 - scrollRatio * 0.6, easedFly);
    const targetY =
      THREE.MathUtils.lerp(-0.9, 0.25 + Math.sin(t * 0.9) * 0.08, easedFly) +
      scrollRatio * 0.35;
    const targetZ = THREE.MathUtils.lerp(-2.0, 0.0, easedFly);

    g.position.set(targetX, targetY, targetZ);

    const mx = state.pointer.x * 0.14;
    const my = state.pointer.y * 0.08;
    g.rotation.set(
      0.16 + my,
      -0.68 + mx * 0.5 + scrollRatio * 0.25,
      -0.22 - mx - scrollRatio * 0.18
    );
  });

  return (
    <group ref={groupRef} scale={0.92}>
      {/* Main Fuselage */}
      <mesh rotation={[Math.PI / 2, 0, 0]}>
        <cylinderGeometry args={[0.16, 0.24, 3.1, 10]} />
        <meshStandardMaterial color="#5D8AA8" metalness={0.55} roughness={0.42} />
      </mesh>
      {/* Nose Cone */}
      <mesh position={[0, 0, 1.95]} rotation={[Math.PI / 2, 0, 0]}>
        <coneGeometry args={[0.16, 0.85, 10]} />
        <meshStandardMaterial color="#0E2242" metalness={0.4} roughness={0.5} />
      </mesh>
      {/* Bubble Canopy */}
      <mesh position={[0, 0.18, 0.92]} scale={[0.7, 0.55, 1.9]}>
        <sphereGeometry args={[0.17, 10, 8]} />
        <meshStandardMaterial color="#D4AF37" metalness={0.75} roughness={0.22} />
      </mesh>
      {/* Compound Delta Wing */}
      <mesh geometry={deltaWingGeo} position={[0, -0.02, 0.15]}>
        <meshStandardMaterial color="#4A7391" metalness={0.5} roughness={0.45} />
      </mesh>
      {/* Single Vertical Tail Fin */}
      <mesh geometry={tailFinGeo} position={[0, 0.14, -0.05]} rotation={[0, Math.PI / 2, 0]}>
        <meshStandardMaterial color="#00308F" metalness={0.45} roughness={0.45} />
      </mesh>
      {/* Afterburner Nozzle */}
      <mesh position={[0, 0, -1.62]} rotation={[Math.PI / 2, 0, 0]}>
        <cylinderGeometry args={[0.18, 0.14, 0.22, 10]} />
        <meshStandardMaterial color="#1E293B" metalness={0.8} roughness={0.3} />
      </mesh>
      {/* Thin Contrail Ribbon */}
      <mesh position={[1.52, -0.02, -3.2]} rotation={[Math.PI / 2, 0, 0]}>
        <cylinderGeometry args={[0.012, 0.002, 4.2, 6]} />
        <meshBasicMaterial color="#F4F1EA" transparent opacity={0.28} />
      </mesh>
      <mesh position={[-1.52, -0.02, -3.2]} rotation={[Math.PI / 2, 0, 0]}>
        <cylinderGeometry args={[0.012, 0.002, 4.2, 6]} />
        <meshBasicMaterial color="#F4F1EA" transparent opacity={0.28} />
      </mesh>
    </group>
  );
}

function SkyParticles() {
  const points = useMemo(() => {
    const count = 90;
    const arr = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      arr[i * 3] = ((i * 37) % 14) - 7;
      arr[i * 3 + 1] = ((i * 19) % 8) - 4;
      arr[i * 3 + 2] = -((i * 13) % 10) - 1;
    }
    return arr;
  }, []);

  return (
    <points>
      <bufferGeometry>
        <bufferAttribute attach="attributes-position" args={[points, 3]} />
      </bufferGeometry>
      <pointsMaterial color="#F4F1EA" size={0.03} transparent opacity={0.35} />
    </points>
  );
}

export default function JetCanvasInner() {
  return (
    <Canvas
      dpr={[1, 1.5]}
      camera={{ position: [0, 0.6, 5.2], fov: 42 }}
      gl={{ alpha: true, antialias: true, powerPreference: "low-power" }}
    >
      <ambientLight intensity={0.95} />
      <directionalLight position={[4, 6, 4]} intensity={1.4} color="#F4F1EA" />
      <directionalLight position={[-4, -2, -2]} intensity={0.45} color="#5D8AA8" />
      <SkyParticles />
      <TejasModel />
    </Canvas>
  );
}
