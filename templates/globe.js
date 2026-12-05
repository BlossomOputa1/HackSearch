(() => {
  const canvas = document.getElementById("hackathon-globe");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const tooltip = document.getElementById("globe-tooltip");
  const btnZoomIn = document.getElementById("globe-zoom-in");
  const btnZoomOut = document.getElementById("globe-zoom-out");
  const btnReset = document.getElementById("globe-reset");
  const reducedMotion =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const DEG = Math.PI / 180;

  // Compact [lat, lon] continent outlines for dot-matrix land rasterization
  const CONTINENTS = [
    // Africa
    [
      [37, 10], [36, -5], [31, -10], [21, -17], [15, -17], [5, -8], [4, 2],
      [6, 4], [4, 9], [-5, 12], [-17, 12], [-29, 17], [-35, 20], [-34, 26],
      [-25, 33], [-15, 41], [-2, 41], [12, 51], [12, 43], [22, 37], [31, 32], [33, 12],
    ],
    // Madagascar
    [[-12, 49], [-20, 44], [-25, 45], [-25, 47], [-15, 50]],
    // Europe
    [
      [36, -9], [43, -9], [48, -4], [52, 5], [57, 8], [62, 5], [70, 20],
      [70, 40], [60, 58], [47, 40], [45, 29], [41, 29], [38, 23], [40, 18],
      [44, 12], [38, 15], [43, 4], [36, -5],
    ],
    // UK & Ireland
    [[50, -5], [58, -6], [58, -2], [51, 1]],
    // Asia & Middle East
    [
      [31, 34], [13, 44], [16, 54], [24, 58], [26, 50], [30, 49], [25, 67],
      [8, 77], [22, 89], [16, 97], [2, 103], [9, 106], [21, 108], [23, 117],
      [31, 122], [39, 127], [43, 133], [54, 141], [62, 163], [67, 175],
      [72, 130], [73, 85], [68, 60], [47, 42], [41, 29],
    ],
    // Japan
    [[31, 130], [36, 136], [44, 145], [41, 141], [34, 135]],
    // Indonesia / Philippines / Borneo
    [[-6, 105], [-8, 115], [-5, 119], [6, 118], [5, 109], [0, 100]],
    [[6, 121], [18, 121], [14, 125], [7, 126]],
    // Australia & NZ
    [
      [-12, 131], [-21, 114], [-34, 115], [-35, 137], [-39, 146], [-28, 153],
      [-19, 146], [-11, 142], [-15, 136],
    ],
    [[-35, 173], [-46, 167], [-45, 171], [-37, 178]],
    // North & Central America
    [
      [70, -162], [60, -148], [49, -125], [33, -118], [23, -106], [16, -95],
      [8, -79], [10, -83], [21, -87], [19, -96], [29, -95], [25, -80],
      [35, -75], [44, -66], [49, -54], [60, -65], [68, -95], [71, -130],
    ],
    // Greenland
    [[60, -44], [70, -54], [81, -55], [81, -20], [69, -24]],
    // South America
    [
      [11, -75], [4, -78], [-5, -81], [-18, -71], [-38, -73], [-54, -70],
      [-52, -66], [-35, -56], [-23, -42], [-6, -35], [0, -50], [8, -61], [11, -68],
    ],
  ];

  function pointInPoly(lat, lon, poly) {
    let inside = false;
    for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
      const yi = poly[i][0];
      const xi = poly[i][1];
      const yj = poly[j][0];
      const xj = poly[j][1];
      const intersect =
        yi > lat !== yj > lat && lon < ((xj - xi) * (lat - yi)) / (yj - yi + 1e-9) + xi;
      if (intersect) inside = !inside;
    }
    return inside;
  }

  function isLand(lat, lon) {
    for (let i = 0; i < CONTINENTS.length; i++) {
      if (pointInPoly(lat, lon, CONTINENTS[i])) return true;
    }
    return false;
  }

  // Precompute horizontal latitude bands of land dots (just like GitHub Wrapped)
  const landDots = [];
  for (let lat = -57; lat <= 75; lat += 2.6) {
    const latRad = lat * DEG;
    const cosLat = Math.cos(latRad);
    const sinLat = Math.sin(latRad);
    const stepLon = Math.max(2.6, 2.6 / Math.max(0.22, cosLat));
    for (let lon = -180; lon < 180; lon += stepLon) {
      if (isLand(lat, lon)) {
        const lonRad = lon * DEG;
        landDots.push({
          x: cosLat * Math.sin(lonRad),
          y: sinLat,
          z: cosLat * Math.cos(lonRad),
        });
      }
    }
  }

  function latLonToVec(lat, lon) {
    const la = lat * DEG;
    const lo = lon * DEG;
    const cl = Math.cos(la);
    return { x: cl * Math.sin(lo), y: Math.sin(la), z: cl * Math.cos(lo) };
  }

  // Camera starts centered over Nigeria & Africa (lon ~ 14E, lat ~ 6N)
  const DEFAULT_LON = 14 * DEG;
  const DEFAULT_LAT = 6 * DEG;
  let rotLon = DEFAULT_LON;
  let rotLat = DEFAULT_LAT;
  let targetLon = null;
  let targetLat = null;
  let velLon = 0;
  let velLat = 0;
  let zoom = 1;
  let targetZoom = 1;
  let dragging = false;
  let dragMoved = false;
  let lastX = 0;
  let lastY = 0;
  let hoveredPin = null;
  let projectedPins = [];

  function collectPins() {
    const cards = document.querySelectorAll("[data-card]");
    const list = [];
    cards.forEach(card => {
      if (card.hidden) return;
      const lat = parseFloat(card.dataset.lat || "");
      const lon = parseFloat(card.dataset.lon || "");
      if (Number.isNaN(lat) || Number.isNaN(lon)) return;
      const titleEl = card.querySelector(".card-title a");
      const cdEl = card.querySelector("[data-countdown]");
      const prizeEl = card.querySelector(".prize-pill");
      list.push({
        id: card.dataset.id,
        card,
        title: titleEl ? titleEl.textContent.trim() : "Opportunity",
        label: card.dataset.pinLabel || "Global",
        category: card.dataset.category || "",
        isAfrica: card.dataset.africa === "1",
        isClosing: card.dataset.status === "closing_soon",
        countdown: cdEl && !cdEl.hidden ? cdEl.textContent.trim() : "",
        prize: prizeEl ? prizeEl.textContent.replace(/^PRIZE\s*·\s*/i, "").trim() : "",
        lat,
        lon,
        vec: latLonToVec(lat, lon),
      });
    });
    return list;
  }

  let pins = collectPins();
  const hubLagos = latLonToVec(6.52, 3.38);

  function project(v, cosLon, sinLon, cosLat, sinLat, cx, cy, r) {
    // Rotate around Y by -rotLon, then around X by rotLat
    const x1 = v.x * cosLon - v.z * sinLon;
    const z1 = v.x * sinLon + v.z * cosLon;
    const y2 = v.y * cosLat - z1 * sinLat;
    const z2 = v.y * sinLat + z1 * cosLat;
    return { sx: cx + x1 * r, sy: cy - y2 * r, z: z2 };
  }

  let width = 0;
  let height = 0;
  let dpr = 1;

  function resize() {
    const rect = canvas.parentElement.getBoundingClientRect();
    width = Math.max(240, Math.floor(rect.width));
    height = Math.max(240, Math.floor(rect.height));
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function getPalette() {
    const isLight = document.documentElement.getAttribute("data-theme") === "light";
    if (isLight) {
      return {
        sphereFill: "#ebe9e2",
        sphereStroke: "rgba(10, 10, 10, 0.22)",
        glowInner: "rgba(10, 10, 10, 0.08)",
        grid: "rgba(10, 10, 10, 0.07)",
        dotFront: "rgba(10, 10, 10, 0.62)",
        dotEdge: "rgba(10, 10, 10, 0.22)",
        arc: "rgba(10, 10, 10, 0.22)",
        pinFill: "#0a0a0a",
        pinRing: "#ffffff",
        pinPulse: "rgba(10, 10, 10, 0.35)",
      };
    }
    return {
      sphereFill: "#0d0d0f",
      sphereStroke: "rgba(242, 242, 240, 0.2)",
      glowInner: "rgba(242, 242, 240, 0.09)",
      grid: "rgba(242, 242, 240, 0.06)",
      dotFront: "rgba(242, 242, 240, 0.72)",
      dotEdge: "rgba(242, 242, 240, 0.2)",
      arc: "rgba(242, 242, 240, 0.24)",
      pinFill: "#f2f2f0",
      pinRing: "#0a0a0a",
      pinPulse: "rgba(242, 242, 240, 0.42)",
    };
  }

  function drawArc(v1, v2, cosLon, sinLon, cosLat, sinLat, cx, cy, r, color) {
    ctx.beginPath();
    let started = false;
    const steps = 22;
    for (let i = 0; i <= steps; i++) {
      const t = i / steps;
      const mx = v1.x * (1 - t) + v2.x * t;
      const my = v1.y * (1 - t) + v2.y * t;
      const mz = v1.z * (1 - t) + v2.z * t;
      const len = Math.hypot(mx, my, mz) || 1;
      const lift = 1 + 0.12 * Math.sin(Math.PI * t);
      const p = project(
        { x: (mx / len) * lift, y: (my / len) * lift, z: (mz / len) * lift },
        cosLon, sinLon, cosLat, sinLat, cx, cy, r
      );
      if (p.z > 0.02) {
        if (!started) {
          ctx.moveTo(p.sx, p.sy);
          started = true;
        } else {
          ctx.lineTo(p.sx, p.sy);
        }
      } else {
        started = false;
      }
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.stroke();
  }

  function render(ts) {
    if (!width) resize();
    ctx.clearRect(0, 0, width, height);

    if (!dragging) {
      if (targetLon !== null && targetLat !== null) {
        rotLon += (targetLon - rotLon) * 0.08;
        rotLat += (targetLat - rotLat) * 0.08;
        if (Math.abs(targetLon - rotLon) < 0.002 && Math.abs(targetLat - rotLat) < 0.002) {
          targetLon = null;
          targetLat = null;
        }
      } else {
        rotLon += velLon;
        rotLat = Math.max(-1.05, Math.min(1.05, rotLat + velLat));
        velLon *= 0.93;
        velLat *= 0.93;
        if (!reducedMotion && Math.abs(velLon) < 0.0005 && !hoveredPin) {
          rotLon += 0.0022;
        }
      }
    }
    zoom += (targetZoom - zoom) * 0.14;

    const pal = getPalette();
    const cx = width * 0.5;
    const cy = height * 0.5;
    const baseR = Math.min(width, height) * 0.41 * zoom;

    // Subtle atmospheric outer halo
    const halo = ctx.createRadialGradient(cx, cy, baseR * 0.78, cx, cy, baseR * 1.2);
    halo.addColorStop(0, pal.glowInner);
    halo.addColorStop(1, "transparent");
    ctx.fillStyle = halo;
    ctx.beginPath();
    ctx.arc(cx, cy, baseR * 1.2, 0, Math.PI * 2);
    ctx.fill();

    // Sphere body
    ctx.beginPath();
    ctx.arc(cx, cy, baseR, 0, Math.PI * 2);
    ctx.fillStyle = pal.sphereFill;
    ctx.fill();
    ctx.lineWidth = 1.2;
    ctx.strokeStyle = pal.sphereStroke;
    ctx.stroke();

    const cosLon = Math.cos(rotLon);
    const sinLon = Math.sin(rotLon);
    const cosLat = Math.cos(rotLat);
    const sinLat = Math.sin(rotLat);

    // Subtle latitude rings (-30, 0, 30)
    ctx.strokeStyle = pal.grid;
    ctx.lineWidth = 0.8;
    for (const glat of [-30, 0, 30]) {
      ctx.beginPath();
      let open = false;
      for (let glon = -180; glon <= 180; glon += 8) {
        const p = project(latLonToVec(glat, glon), cosLon, sinLon, cosLat, sinLat, cx, cy, baseR);
        if (p.z > 0) {
          if (!open) {
            ctx.moveTo(p.sx, p.sy);
            open = true;
          } else {
            ctx.lineTo(p.sx, p.sy);
          }
        } else {
          open = false;
        }
      }
      ctx.stroke();
    }

    // Dotted continents
    const dotSize = Math.max(1.15, baseR * 0.0095);
    for (let i = 0; i < landDots.length; i++) {
      const p = project(landDots[i], cosLon, sinLon, cosLat, sinLat, cx, cy, baseR);
      if (p.z <= 0) continue;
      ctx.fillStyle = p.z > 0.38 ? pal.dotFront : pal.dotEdge;
      ctx.beginPath();
      ctx.arc(p.sx, p.sy, dotSize, 0, Math.PI * 2);
      ctx.fill();
    }

    // Great-circle signal arcs from Lagos hub to visible global pins
    for (let i = 0; i < Math.min(pins.length, 10); i++) {
      const pin = pins[i];
      if (!pin.isAfrica) {
        drawArc(hubLagos, pin.vec, cosLon, sinLon, cosLat, sinLat, cx, cy, baseR, pal.arc);
      }
    }

    // Live Hackathon Pins
    const pulsePhase = reducedMotion ? 0.4 : ((ts || 0) % 2200) / 2200;
    projectedPins = [];
    for (let i = 0; i < pins.length; i++) {
      const pin = pins[i];
      const p = project(pin.vec, cosLon, sinLon, cosLat, sinLat, cx, cy, baseR);
      if (p.z <= 0.05) continue;
      projectedPins.push({ pin, sx: p.sx, sy: p.sy, z: p.z });

      const isHovered = hoveredPin && hoveredPin.id === pin.id;
      const pinR = isHovered ? 6.5 : pin.isAfrica ? 5.2 : 4.2;

      // Pulsing beacon ring
      if (pin.isClosing || pin.isAfrica || isHovered) {
        const ringR = pinR + pulsePhase * 11;
        ctx.beginPath();
        ctx.arc(p.sx, p.sy, ringR, 0, Math.PI * 2);
        ctx.strokeStyle = pal.pinPulse;
        ctx.globalAlpha = Math.max(0, 1 - pulsePhase);
        ctx.lineWidth = 1.3;
        ctx.stroke();
        ctx.globalAlpha = 1;
      }

      // Outer contrast halo + inner bright core
      ctx.beginPath();
      ctx.arc(p.sx, p.sy, pinR + 2, 0, Math.PI * 2);
      ctx.fillStyle = pal.pinRing;
      ctx.fill();

      ctx.beginPath();
      ctx.arc(p.sx, p.sy, pinR, 0, Math.PI * 2);
      ctx.fillStyle = pal.pinFill;
      ctx.fill();
    }

    requestAnimationFrame(render);
  }

  function findNearestPin(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    const mx = clientX - rect.left;
    const my = clientY - rect.top;
    let best = null;
    let bestDist = 18;
    for (const item of projectedPins) {
      const d = Math.hypot(item.sx - mx, item.sy - my);
      if (d < bestDist) {
        bestDist = d;
        best = item;
      }
    }
    return best;
  }

  function updateTooltip(hit) {
    if (!tooltip) return;
    if (!hit) {
      hoveredPin = null;
      tooltip.hidden = true;
      canvas.style.cursor = dragging ? "grabbing" : "grab";
      return;
    }
    hoveredPin = hit.pin;
    canvas.style.cursor = "pointer";
    const meta = [hit.pin.label, hit.pin.prize, hit.pin.countdown].filter(Boolean).join(" · ");
    tooltip.innerHTML = "";
    const strong = document.createElement("strong");
    strong.textContent = hit.pin.title;
    const sub = document.createElement("span");
    sub.textContent = meta;
    tooltip.append(strong, sub);
    tooltip.hidden = false;
    const left = Math.min(Math.max(12, hit.sx + 12), Math.max(12, width - 230));
    const top = Math.max(12, hit.sy - 52);
    tooltip.style.transform = `translate3d(${Math.round(left)}px, ${Math.round(top)}px, 0)`;
  }

  canvas.addEventListener("pointerdown", e => {
    dragging = true;
    dragMoved = false;
    targetLon = null;
    targetLat = null;
    lastX = e.clientX;
    lastY = e.clientY;
    canvas.setPointerCapture(e.pointerId);
    canvas.style.cursor = "grabbing";
  });

  canvas.addEventListener("pointermove", e => {
    if (dragging) {
      const dx = e.clientX - lastX;
      const dy = e.clientY - lastY;
      if (Math.abs(dx) + Math.abs(dy) > 3) dragMoved = true;
      velLon = -dx * 0.0055;
      velLat = dy * 0.0055;
      rotLon += velLon;
      rotLat = Math.max(-1.05, Math.min(1.05, rotLat + velLat));
      lastX = e.clientX;
      lastY = e.clientY;
      updateTooltip(null);
      return;
    }
    updateTooltip(findNearestPin(e.clientX, e.clientY));
  });

  canvas.addEventListener("pointerup", e => {
    const wasClick = !dragMoved;
    dragging = false;
    canvas.style.cursor = "grab";
    if (wasClick) {
      const hit = findNearestPin(e.clientX, e.clientY);
      if (hit && hit.pin.card) {
        hit.pin.card.scrollIntoView({ behavior: reducedMotion ? "auto" : "smooth", block: "center" });
        hit.pin.card.classList.remove("globe-spotlight");
        void hit.pin.card.offsetWidth;
        hit.pin.card.classList.add("globe-spotlight");
      }
    }
  });

  canvas.addEventListener("pointerleave", () => {
    if (!dragging) updateTooltip(null);
  });

  if (btnZoomIn) {
    btnZoomIn.addEventListener("click", () => {
      targetZoom = Math.min(1.55, targetZoom + 0.18);
    });
  }
  if (btnZoomOut) {
    btnZoomOut.addEventListener("click", () => {
      targetZoom = Math.max(0.78, targetZoom - 0.18);
    });
  }
  if (btnReset) {
    btnReset.addEventListener("click", () => {
      targetZoom = 1;
      targetLon = DEFAULT_LON;
      targetLat = DEFAULT_LAT;
      velLon = 0;
      velLat = 0;
    });
  }

  // Expose live sync hook so filtering in app.js updates globe pins & camera smoothly
  window.hackSearchGlobe = {
    refreshPins() {
      pins = collectPins();
    },
    focusRegion(regionKey) {
      if (regionKey === "africa" || regionKey === "nigeria") {
        targetLon = 16 * DEG;
        targetLat = 5 * DEG;
      } else if (regionKey === "global") {
        targetLon = -18 * DEG;
        targetLat = 18 * DEG;
      }
    },
  };

  window.addEventListener("resize", resize);
  resize();
  requestAnimationFrame(render);
})();
