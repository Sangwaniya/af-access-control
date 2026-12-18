(function () {
  "use strict";

  const PROFILES = ["cinematic", "balanced", "minimal", "off"];

  function hasReducedMotion() {
    return window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }

  function detectWebGL() {
    if (window.__ANPR_NO_WEBGL) return { ok: false, software: true, renderer: "disabled" };
    try {
      const c = document.createElement("canvas");
      const gl = c.getContext("webgl") || c.getContext("experimental-webgl");
      if (!gl) return { ok: false, software: true, renderer: "none" };
      const dbg = gl.getExtension("WEBGL_debug_renderer_info");
      const ren = dbg ? String(gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) || "") : "";
      const sw = /swiftshader|llvmpipe|software/i.test(ren);
      return { ok: true, software: sw, renderer: ren || "webgl" };
    } catch (_) {
      return { ok: false, software: true, renderer: "error" };
    }
  }

  function loadThree(cb) {
    if (window.THREE) { cb(window.THREE); return; }
    const s = document.createElement("script");
    s.src = "/static/vendor/three.min.js";
    s.async = true;
    s.onload = () => cb(window.THREE);
    s.onerror = () => cb(null);
    document.head.appendChild(s);
  }

  function buildDeltaJet(THREE) {
    const group = new THREE.Group();
    const hullMat = new THREE.MeshStandardMaterial({ color: 0x5d8aa8, roughness: 0.45, metalness: 0.35 });
    const darkMat = new THREE.MeshStandardMaterial({ color: 0x132c52, roughness: 0.6, metalness: 0.4 });
    const goldMat = new THREE.MeshBasicMaterial({ color: 0xd4af37 });

    // Fuselage
    const fuse = new THREE.Mesh(new THREE.ConeGeometry(0.28, 2.4, 8), hullMat);
    fuse.rotation.x = Math.PI / 2;
    group.add(fuse);

    // Delta wings (Tejas-style cropped delta)
    const wingShape = new THREE.Shape();
    wingShape.moveTo(0, 0.7);
    wingShape.lineTo(1.5, -0.75);
    wingShape.lineTo(1.5, -0.95);
    wingShape.lineTo(-1.5, -0.95);
    wingShape.lineTo(-1.5, -0.75);
    wingShape.closePath();
    const wingGeo = new THREE.ExtrudeGeometry(wingShape, { depth: 0.05, bevelEnabled: false });
    const wing = new THREE.Mesh(wingGeo, hullMat);
    wing.rotation.x = -Math.PI / 2;
    wing.position.y = -0.02;
    group.add(wing);

    // Vertical tail fin
    const fin = new THREE.Mesh(new THREE.BoxGeometry(0.06, 0.55, 0.65), darkMat);
    fin.position.set(0, 0.28, -0.72);
    group.add(fin);

    // Canopy
    const canopy = new THREE.Mesh(new THREE.SphereGeometry(0.16, 8, 6), darkMat);
    canopy.scale.set(0.8, 0.7, 2.1);
    canopy.position.set(0, 0.16, 0.35);
    group.add(canopy);

    // Subtle afterburner ring
    const burner = new THREE.Mesh(new THREE.RingGeometry(0.08, 0.14, 12), goldMat);
    burner.position.set(0, 0, -1.21);
    group.add(burner);

    return group;
  }

  window.AnprScene3D = {
    mount: function (opts) {
      const container = opts.container;
      if (!container) return { pause: () => {}, resume: () => {}, dispose: () => {}, profile: () => "off" };

      const mode = opts.mode || "idle"; // boot | ambient | idle | health
      const threshold = Number(opts.fpsThreshold || 24);
      const maxFps = Number(opts.maxFps || 30);
      const maxDpr = Math.min(1.5, Number(opts.maxDpr || 1.5));

      let profile = opts.profile || "cinematic";
      if (hasReducedMotion()) profile = "off";
      const glInfo = detectWebGL();
      if (!glInfo.ok) profile = "minimal";
      else if (glInfo.software && profile === "cinematic") profile = "balanced";

      const state = {
        profile,
        paused: false,
        disposed: false,
        renderer: null,
        scene: null,
        camera: null,
        rafId: 0,
        lowFpsSince: 0,
        frameCount: 0,
        fpsWindowStart: performance.now(),
        lastDraw: 0,
        mouseX: 0,
        mouseY: 0,
      };

      function notifyGovernor() {
        window.__ANPR_GOVERNOR_PROFILE = state.profile;
        document.documentElement.setAttribute("data-governor", state.profile);
        if (typeof opts.onProfileChange === "function") opts.onProfileChange(state.profile);
      }
      notifyGovernor();

      function disposeRenderer() {
        if (state.rafId) cancelAnimationFrame(state.rafId);
        state.rafId = 0;
        if (state.scene) {
          state.scene.traverse((obj) => {
            if (obj.geometry) obj.geometry.dispose();
            if (obj.material) {
              const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
              mats.forEach((m) => m && m.dispose && m.dispose());
            }
          });
        }
        if (state.renderer) {
          state.renderer.dispose();
          if (state.renderer.domElement && state.renderer.domElement.parentNode) {
            state.renderer.domElement.parentNode.removeChild(state.renderer.domElement);
          }
        }
        state.renderer = null;
        state.scene = null;
      }

      if (state.profile === "minimal" || state.profile === "off") {
        return {
          pause: () => { state.paused = true; },
          resume: () => { state.paused = false; },
          dispose: disposeRenderer,
          profile: () => state.profile,
        };
      }

      loadThree((THREE) => {
        if (!THREE || state.disposed || state.profile === "minimal" || state.profile === "off") {
          state.profile = "minimal";
          notifyGovernor();
          return;
        }
        const w = Math.max(300, container.clientWidth || 640);
        const h = Math.max(200, container.clientHeight || 360);
        let renderer;
        try {
          renderer = new THREE.WebGLRenderer({ alpha: true, antialias: state.profile === "cinematic", powerPreference: "low-power" });
        } catch (_) {
          state.profile = "minimal";
          notifyGovernor();
          return;
        }
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, maxDpr));
        renderer.setSize(w, h);
        renderer.domElement.style.width = "100%";
        renderer.domElement.style.height = "100%";
        renderer.domElement.style.display = "block";
        container.innerHTML = "";
        container.appendChild(renderer.domElement);

        const scene = new THREE.Scene();
        const camera = new THREE.PerspectiveCamera(45, w / h, 0.1, 100);
        camera.position.set(0, 1.4, 6.2);

        scene.add(new THREE.AmbientLight(0xdbeafe, 0.9));
        const dir = new THREE.DirectionalLight(0xf4f1ea, 1.1);
        dir.position.set(4, 6, 4);
        scene.add(dir);

        const jet = buildDeltaJet(THREE);
        scene.add(jet);

        // Layered cloud planes (fewer in balanced)
        const clouds = [];
        const cloudCount = state.profile === "cinematic" ? 6 : 3;
        const cloudMat = new THREE.MeshBasicMaterial({ color: 0x5d8aa8, transparent: true, opacity: 0.14 });
        for (let i = 0; i < cloudCount; i++) {
          const pl = new THREE.Mesh(new THREE.PlaneGeometry(5.5, 1.2), cloudMat);
          pl.position.set((i - 2.5) * 2.2, -1.2 + (i % 2) * 0.5, -2 - i * 0.8);
          scene.add(pl);
          clouds.push(pl);
        }

        // Subtle radar ring for idle/health
        let radarRing = null;
        if (mode === "idle" || mode === "health") {
          radarRing = new THREE.Mesh(
            new THREE.RingGeometry(2.1, 2.15, 48),
            new THREE.MeshBasicMaterial({ color: 0x5d8aa8, transparent: true, opacity: 0.25, side: THREE.DoubleSide })
          );
          radarRing.rotation.x = Math.PI / 2;
          radarRing.position.y = -1.1;
          scene.add(radarRing);
        }

        state.renderer = renderer;
        state.scene = scene;
        state.camera = camera;

        const onMouse = (e) => {
          state.mouseX = (e.clientX / Math.max(1, window.innerWidth) - 0.5) * 0.6;
          state.mouseY = (e.clientY / Math.max(1, window.innerHeight) - 0.5) * 0.3;
        };
        if (mode === "ambient") window.addEventListener("mousemove", onMouse, { passive: true });

        const startTs = performance.now();
        function tick(now) {
          if (state.disposed) return;
          state.rafId = requestAnimationFrame(tick);
          if (state.paused || document.hidden) return;
          const minInterval = 1000 / maxFps;
          if (now - state.lastDraw < minInterval) return;
          state.lastDraw = now;

          // Governor FPS check
          state.frameCount++;
          if (now - state.fpsWindowStart >= 1000) {
            const fps = (state.frameCount * 1000) / (now - state.fpsWindowStart);
            state.frameCount = 0;
            state.fpsWindowStart = now;
            if (fps < threshold) {
              if (!state.lowFpsSince) state.lowFpsSince = now;
              if (now - state.lowFpsSince >= 5000) {
                const idx = PROFILES.indexOf(state.profile);
                if (idx >= 0 && idx < PROFILES.length - 1) {
                  state.profile = PROFILES[idx + 1];
                  state.lowFpsSince = 0;
                  console.warn("[ANPR Governor] Downgrading 3D profile to:", state.profile);
                  notifyGovernor();
                  if (state.profile === "minimal" || state.profile === "off") {
                    disposeRenderer();
                    return;
                  }
                }
              }
            } else {
              state.lowFpsSince = 0;
            }
          }

          const t = (now - startTs) / 1000;
          if (mode === "boot") {
            jet.position.set(-4.5 + Math.min(t, 2.6) * 3.5, Math.sin(t * 2) * 0.2, 0);
            jet.rotation.set(0.05, Math.PI / 2, -0.25);
          } else {
            jet.position.set(Math.sin(t * 0.45) * 1.4 + state.mouseX, Math.cos(t * 0.7) * 0.25 - state.mouseY, 0);
            jet.rotation.set(Math.sin(t * 0.7) * 0.08, Math.cos(t * 0.45) * 0.25, -Math.cos(t * 0.45) * 0.28);
          }
          clouds.forEach((c, idx) => {
            c.position.x -= 0.012 * (idx + 1);
            if (c.position.x < -6) c.position.x = 6;
          });
          if (radarRing) radarRing.rotation.z += 0.01;
          renderer.render(scene, camera);
        }
        state.rafId = requestAnimationFrame(tick);
      });

      return {
        pause: () => { state.paused = true; },
        resume: () => { state.paused = false; },
        dispose: () => { state.disposed = true; disposeRenderer(); },
        profile: () => state.profile,
      };
    },
  };
})();
