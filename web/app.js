// Puget Sound Hazards Explorer: the front end.
// It calls the wa-quakes-api back end and draws the results on an ArcGIS map.

// Where the API lives: your own computer while developing, Render once published.
const LOCAL = ["localhost", "127.0.0.1"].includes(window.location.hostname);
const API_URL = LOCAL ? "http://127.0.0.1:8000" : "https://wa-quakes-api.onrender.com";

require([
  "esri/Map",
  "esri/views/MapView",
  "esri/layers/GraphicsLayer",
  "esri/Graphic",
  "esri/geometry/Circle",
  "esri/geometry/Point",
  "esri/layers/GeoJSONLayer",
], (Map, MapView, GraphicsLayer, Graphic, Circle, Point, GeoJSONLayer) => {
  // Layers, bottom to top: highways, magnetic edges, search circle, faults,
  // earthquakes, and the marker for a route + ARM lookup.
  const cityLayer = new GraphicsLayer({ title: "Cities (flood exposure)" });
  const floodLayer = new GraphicsLayer({ title: "FEMA flood zones" });
  const highwayLayer = new GraphicsLayer({ title: "State highways" });
  const markerLayer = new GraphicsLayer({ title: "Highway location" });
  const culvertLayer = new GraphicsLayer({ title: "Fish passage barriers" });
  const edgeLayer = new GraphicsLayer({ title: "Magnetic edges" });
  const searchLayer = new GraphicsLayer({ title: "Search area" });
  const faultLayer = new GraphicsLayer({ title: "Faults" });
  const quakeLayer = new GraphicsLayer({ title: "Earthquakes" });

  // What elevation data exists here: one outline per public source, found with
  // Fetchez (see "Data coverage map" in the README). It's a static file next to this
  // page, so it works even while the API is asleep. Hidden until the box is checked.
  const COVERAGE_COLORS = {
    wadnr: [22, 163, 74],     // WA DNR lidar: green
    tnm: [124, 58, 237],      // USGS 3DEP: purple
    dav: [234, 88, 12],       // NOAA Digital Coast lidar: orange
    nos_hydro: [8, 145, 178], // NOAA hydrographic surveys: teal
    charts: [37, 99, 235],    // NOAA charts: blue
    multibeam: [190, 24, 93], // NOAA multibeam: pink
  };
  const coverageLayer = new GeoJSONLayer({
    url: "data/coverage.geojson",
    title: "Data coverage",
    visible: false,
    // A source that covers the whole area tells you nothing by its shape, and its fill
    // would tint the entire map. So: whole-area sources get a thin dashed outline and
    // no fill; sources that vary (the real finding) get a light fill.
    renderer: {
      type: "unique-value",
      valueExpression: "IIf($feature.pct_of_region >= 99, $feature.source + '_all', $feature.source)",
      uniqueValueInfos: Object.entries(COVERAGE_COLORS).flatMap(([source, rgb]) => [
        {
          value: source,
          symbol: { type: "simple-fill", color: [...rgb, 0.18], outline: { color: rgb, width: 1.5 } },
        },
        {
          value: `${source}_all`,
          symbol: {
            type: "simple-fill",
            color: [0, 0, 0, 0],
            outline: { color: [...rgb, 0.8], width: 1.25, style: "dash" },
          },
        },
      ]),
    },
  });

  const map = new Map({ basemap: "osm", layers: [coverageLayer, cityLayer, floodLayer, highwayLayer, edgeLayer, searchLayer, faultLayer, culvertLayer, quakeLayer, markerLayer] });
  const view = new MapView({
    container: "viewDiv",
    map,
    center: [-122.335, 47.608], // downtown Seattle (longitude, latitude)
    zoom: 9,
  });

  // The controls in the side panel.
  const radiusInput = document.getElementById("radius");
  const radiusLabel = document.getElementById("radiusLabel");
  const magSelect = document.getElementById("minMag");
  const statusEl = document.getElementById("status");
  const listEl = document.getElementById("results");

  // The coverage toggle and its legend (built from the file, so the numbers always
  // match the last coverage run).
  const coverageToggle = document.getElementById("coverageToggle");
  const coverageLegend = document.getElementById("coverageLegend");
  coverageToggle.addEventListener("change", () => {
    coverageLayer.visible = coverageToggle.checked;
    coverageLegend.hidden = !coverageToggle.checked;
  });
  coverageLayer
    .queryFeatures({ where: "1=1", outFields: ["*"], returnGeometry: false })
    .then(({ features }) => {
      const items = features
        .map((f) => f.attributes)
        .sort((a, b) => a.pct_of_region - b.pct_of_region) // the sources that vary come first
        .map((a) => {
          const rgb = (COVERAGE_COLORS[a.source] || [107, 114, 128]).join(",");
          const isBox = a.shape && a.shape.includes("bounding_box");
          const whole = a.pct_of_region >= 99;
          let text;
          if (isBox) {
            text = `${a.files} projects; their rectangles cover the area, but actual lidar may not (it can't see under water)`;
          } else if (whole) {
            text = `${a.files} files, covers the whole area`;
          } else {
            text = `${a.files} files, ${a.pct_of_region}% of the area`;
          }
          // The swatch matches the map: dashed and empty for whole-area sources, filled otherwise.
          const swatch = whole
            ? `border: 2px dashed rgb(${rgb}); background: transparent`
            : `border: 2px solid rgb(${rgb}); background: rgba(${rgb}, 0.2)`;
          return `<li><span class="swatch" style="${swatch}"></span><strong>${a.label}</strong>: ${text}</li>`;
        });
      coverageLegend.innerHTML = items.join("");
    })
    .catch(() => {
      // No coverage file published yet: hide the option instead of showing a broken one.
      document.getElementById("coverageBox").hidden = true;
    });

  radiusInput.addEventListener("input", () => {
    radiusLabel.textContent = radiusInput.value;
  });

  // When the API answers with an error, show its own explanation if it sent one.
  async function errorText(response, what) {
    try {
      const body = await response.json();
      if (body.detail) return `${what}: ${typeof body.detail === "string" ? body.detail : "invalid request"}`;
    } catch (err) {
      // not JSON; fall through
    }
    return `${what} returned ${response.status}`;
  }

  function setStatus(message, isError = false) {
    statusEl.textContent = message;
    statusEl.classList.toggle("error", isError);
  }

  // On start-up, check that the API is reachable. The free online server sleeps when
  // nobody has used it for a while, so the first request can take up to a minute.
  // If it's slow, say so instead of leaving the visitor wondering, and retry if it fails.
  async function checkHealth() {
    const slowTimer = setTimeout(() => {
      setStatus("Waking up the server (free hosting sleeps when idle). This can take up to a minute…");
    }, 3000);
    try {
      for (let attempt = 1; attempt <= 4; attempt++) {
        try {
          const response = await fetch(`${API_URL}/health`);
          if (!response.ok) throw new Error(`health returned ${response.status}`);
          const health = await response.json();
          setStatus(`API connected: ${health.earthquakes} earthquakes loaded. Click the map to search.`);
          return true;
        } catch (err) {
          if (attempt < 4) await new Promise((resolve) => setTimeout(resolve, 5000));
        }
      }
      const hint = LOCAL ? " Is it running? (docker compose up -d)" : " Please try again in a minute.";
      setStatus(`Can't reach the API at ${API_URL}.${hint}`, true);
      return false;
    } finally {
      clearTimeout(slowTimer);
    }
  }

  // Clicking the map searches around that spot, unless you clicked an earthquake
  // (then its pop-up opens instead).
  view.on("click", async (event) => {
    const hit = await view.hitTest(event, { include: [quakeLayer, faultLayer, edgeLayer, markerLayer, culvertLayer] });
    if (hit.results.length > 0) return;
    search(event.mapPoint.latitude, event.mapPoint.longitude);
  });

  async function search(lat, lon) {
    const km = Number(radiusInput.value);
    const minMag = magSelect.value;
    const params = new URLSearchParams({ lat: lat.toFixed(5), lon: lon.toFixed(5), km, limit: 200 });
    if (minMag) params.set("min_mag", minMag);

    setStatus("Searching…");
    const faultParams = new URLSearchParams({ lat: lat.toFixed(5), lon: lon.toFixed(5), km });
    // The nearest state highway is a bonus: if it fails, the search still works.
    const highwayPromise = nearestHighway(lat, lon);
    const floodPromise = floodHere(lat, lon);
    let data;
    let faults;
    try {
      // Ask for earthquakes and faults at the same time, and wait for both.
      const [quakeRes, faultRes] = await Promise.all([
        fetch(`${API_URL}/earthquakes/near?${params}`),
        fetch(`${API_URL}/faults/near?${faultParams}`),
      ]);
      if (!quakeRes.ok) throw new Error(await errorText(quakeRes, "Earthquake search"));
      if (!faultRes.ok) throw new Error(await errorText(faultRes, "Fault search"));
      data = await quakeRes.json();
      faults = await faultRes.json();
    } catch (err) {
      setStatus(`Search failed. ${err.message}`, true);
      return;
    }

    drawSearchArea(lat, lon, km);
    drawFaults(faults.features);
    const graphics = drawQuakes(data.features);
    listResults(graphics);
    const magText = minMag ? ` at magnitude ${minMag}+` : "";
    const highway = await highwayPromise;
    const flood = await floodPromise;
    setStatus(
      `${data.count} earthquake${data.count === 1 ? "" : "s"}${magText} and ` +
        `${faults.count} fault section${faults.count === 1 ? "" : "s"} within ${km} km.` +
        (highway ? ` ${highway}` : "") +
        (flood ? ` ${flood}` : ""),
    );
  }

  // Fault lines from the USGS Quaternary Fault and Fold Database.
  function drawFaults(features) {
    faultLayer.removeAll();
    for (const f of features) {
      const p = f.properties;
      // GeoJSON MultiLineString coordinates become ArcGIS polyline "paths".
      const paths = f.geometry.type === "LineString" ? [f.geometry.coordinates] : f.geometry.coordinates;
      faultLayer.add(
        new Graphic({
          geometry: { type: "polyline", paths, spatialReference: { wkid: 4326 } },
          symbol: {
            type: "simple-line",
            color: [130, 60, 20, 0.9],
            width: p.line_type === "Well constrained" ? 2.5 : 1.5,
            style: p.line_type === "Inferred" ? "short-dash" : "solid",
          },
          attributes: {
            ...p,
            section_name: p.section_name ?? "none",
            slip_rate: p.slip_rate ?? "unknown",
            age: p.age ?? "unknown",
            line_type: p.line_type ?? "unknown",
          },
          popupTemplate: {
            title: "{fault_name}",
            content:
              "<b>Section:</b> {section_name}<br><b>Most recent movement:</b> {age} years ago<br>" +
              "<b>Slip rate:</b> {slip_rate}<br><b>How well located:</b> {line_type}<br>" +
              "<b>Distance from your click:</b> {distance_km} km<br>" +
              '<a href="{fault_url}" target="_blank" rel="noopener">USGS fault report</a>',
          },
        }),
      );
    }
  }

  function drawSearchArea(lat, lon, km) {
    searchLayer.removeAll();
    const center = new Point({ latitude: lat, longitude: lon });
    // geodesic: true draws a true circle on the Earth's surface, matching PostGIS geography.
    const circle = new Circle({ center, radius: km, radiusUnit: "kilometers", geodesic: true });
    searchLayer.addMany([
      new Graphic({
        geometry: circle,
        symbol: {
          type: "simple-fill",
          color: [30, 58, 95, 0.08],
          outline: { color: [30, 58, 95, 0.8], width: 1.5 },
        },
      }),
      new Graphic({
        geometry: center,
        symbol: { type: "simple-marker", style: "cross", size: 12, outline: { color: [30, 58, 95], width: 2 } },
      }),
    ]);
  }

  // One graphic per earthquake. Bigger magnitude = bigger circle.
  function drawQuakes(features) {
    quakeLayer.removeAll();
    const graphics = features.map((f) => {
      const p = f.properties;
      const mag = p.magnitude ?? 0;
      return new Graphic({
        geometry: { type: "point", longitude: f.geometry.coordinates[0], latitude: f.geometry.coordinates[1] },
        symbol: {
          type: "simple-marker",
          size: 6 + 4 * Math.max(mag, 0),
          color: [214, 69, 65, 0.75],
          outline: { color: "white", width: 1 },
        },
        attributes: {
          ...p,
          magnitude: mag.toFixed(1),
          when: new Date(p.occurred_at).toLocaleString(),
          depth: p.depth_km == null ? "unknown" : p.depth_km.toFixed(1),
        },
        popupTemplate: {
          title: "M{magnitude}: {place}",
          content:
            "<b>When:</b> {when}<br><b>Depth:</b> {depth} km<br>" +
            "<b>Distance from your click:</b> {distance_km} km<br>" +
            '<a href="{url}" target="_blank" rel="noopener">USGS event page</a>',
        },
      });
    });
    quakeLayer.addMany(graphics);
    return graphics;
  }

  // The list in the side panel. Clicking an item zooms to that earthquake.
  // Text is set with textContent (not innerHTML), so data can never inject code into the page.
  function listResults(graphics) {
    listEl.replaceChildren();
    for (const g of graphics) {
      const a = g.attributes;
      const button = document.createElement("button");
      button.textContent = `M${a.magnitude} · ${a.place} · ${a.distance_km} km`;
      button.addEventListener("click", async () => {
        await view.goTo({ target: g, zoom: 12 });
        view.openPopup({ features: [g], location: g.geometry });
      });
      const item = document.createElement("li");
      item.appendChild(button);
      listEl.appendChild(item);
    }
  }

  // FEMA flood risk at a clicked spot, as a sentence (or null), and the flood zones
  // within 1.5 km drawn on the map. Flood data covers 14 Seattle-Tacoma cities' area.
  const FLOOD_COLORS = {
    "100-year": [37, 99, 235],
    "500-year": [245, 158, 11],
    "Levee-protected": [107, 114, 128],
  };

  async function floodHere(lat, lon) {
    const params = new URLSearchParams({ lat: lat.toFixed(5), lon: lon.toFixed(5) });
    try {
      const [atRes, zonesRes] = await Promise.all([
        fetch(`${API_URL}/flood/at?${params}`),
        fetch(`${API_URL}/flood/zones?${params}&km=1.5`),
      ]);
      floodLayer.removeAll();
      if (zonesRes.ok) {
        const zones = await zonesRes.json();
        for (const f of zones.features) {
          if (!f.geometry) continue;
          const rings = f.geometry.type === "Polygon" ? f.geometry.coordinates : f.geometry.coordinates.flat();
          const c = FLOOD_COLORS[f.properties.risk] ?? [100, 100, 100];
          floodLayer.add(
            new Graphic({
              geometry: { type: "polygon", rings, spatialReference: { wkid: 4326 } },
              symbol: { type: "simple-fill", color: [...c, 0.3], outline: { color: [...c, 0.8], width: 0.8 } },
            }),
          );
        }
      }
      if (!atRes.ok) return null;
      const at = await atRes.json();
      const where = at.city ? ` in ${at.city}` : "";
      const here = at.in_flood_zone
        ? `This spot is in the ${at.risk} flood zone (FEMA zone ${at.fld_zone})${where}.`
        : `This spot is not in a mapped FEMA flood zone${where}.`;
      const c = cityExposure[at.city];
      const summary = c
        ? ` ${c.name}: ${c.buildings_exposed.toLocaleString()} of ${c.buildings_all.toLocaleString()} ` +
          `buildings (${c.pct_buildings_exposed}%) are in flood zones.`
        : "";
      const q = cityQuakes[at.city];
      const quakes = q
        ? ` Earthquakes within 10 miles of ${q.city}'s center in the last 30 days: ${q.earthquakes}` +
          (q.earthquakes ? ` (strongest M${q.strongest_magnitude}).` : ".")
        : "";
      return here + summary + quakes;
    } catch (err) {
      return null;
    }
  }

  // City outlines, and each city's flood exposure (shown when you click inside it).
  const cityExposure = {};
  const cityQuakes = {};
  async function loadCities() {
    try {
      const quakeRes = await fetch(`${API_URL}/cities/earthquakes`);
      if (quakeRes.ok) {
        for (const q of (await quakeRes.json()).cities) cityQuakes[q.city] = q;
      }
      const response = await fetch(`${API_URL}/flood/cities`);
      if (!response.ok) return;
      const cities = await response.json();
      for (const f of cities.features) {
        const p = f.properties;
        cityExposure[p.name] = p;
        const rings = f.geometry.type === "Polygon" ? f.geometry.coordinates : f.geometry.coordinates.flat();
        cityLayer.add(
          new Graphic({
            geometry: { type: "polygon", rings, spatialReference: { wkid: 4326 } },
            symbol: {
              type: "simple-fill",
              color: [0, 0, 0, 0],
              outline: { color: [30, 58, 95, 0.6], width: 1.2, style: "dash" },
            },
          }),
        );
      }
    } catch (err) {
      // The map still works without this layer.
    }
  }

  // The nearest state highway to a clicked spot, as a sentence (or null).
  async function nearestHighway(lat, lon) {
    try {
      const params = new URLSearchParams({ lat: lat.toFixed(5), lon: lon.toFixed(5), max_m: 500 });
      const response = await fetch(`${API_URL}/highways/locate?${params}`);
      if (!response.ok) return null;
      const body = await response.json();
      if (body.count === 0) return "No state highway within 500 m of where you clicked.";
      const parts = body.matches.map((m) => `${m.route} at ARM ${m.arm.toFixed(2)} (${Math.round(m.distance_m)} m away)`);
      return `Nearest state highway: ${parts.join("; ")}.`;
    } catch (err) {
      return null;
    }
  }

  // Route + ARM -> a marker on the map.
  document.getElementById("armForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const route = document.getElementById("routeInput").value;
    const arm = document.getElementById("armInput").value;
    const params = new URLSearchParams({ route, arm });
    try {
      const response = await fetch(`${API_URL}/highways/point?${params}`);
      if (!response.ok) throw new Error(await errorText(response, "Highway lookup"));
      const found = await response.json();
      const [lon, lat] = found.geometry.coordinates;
      const p = found.properties;
      const marker = new Graphic({
        geometry: { type: "point", longitude: lon, latitude: lat },
        symbol: { type: "simple-marker", style: "diamond", size: 14, color: [37, 99, 235], outline: { color: "white", width: 1.5 } },
        attributes: { route: p.route, arm: Number(p.arm).toFixed(2), lat: lat.toFixed(5), lon: lon.toFixed(5) },
        popupTemplate: {
          title: "{route}, ARM {arm}",
          content: "<b>Location:</b> {lat}, {lon}<br><i>ARM is WSDOT's accumulated route mile, not the posted milepost.</i>",
        },
      });
      markerLayer.removeAll();
      markerLayer.add(marker);
      await view.goTo({ target: marker, zoom: 13 });
      view.openPopup({ features: [marker], location: marker.geometry });
      setStatus(`${p.route} at ARM ${Number(p.arm).toFixed(2)}.`);
    } catch (err) {
      setStatus(err.message, true);
    }
  });

  // State highway routes from WSDOT. Loaded once, shown all the time.
  async function loadHighways() {
    try {
      const response = await fetch(`${API_URL}/highways`);
      if (!response.ok) return;
      const routes = await response.json();
      for (const f of routes.features) {
        const paths = f.geometry.type === "LineString" ? [f.geometry.coordinates] : f.geometry.coordinates;
        highwayLayer.add(
          new Graphic({
            geometry: { type: "polyline", paths, spatialReference: { wkid: 4326 } },
            symbol: { type: "simple-line", color: [37, 99, 235, 0.55], width: 2 },
          }),
        );
      }
    } catch (err) {
      // The map still works without this layer.
    }
  }

  // WSDOT fish passage barriers, each located on its recorded state route.
  async function loadCulverts() {
    try {
      const response = await fetch(`${API_URL}/culverts`);
      if (!response.ok) return;
      const culverts = await response.json();
      for (const f of culverts.features) {
        const p = f.properties;
        const located = p.located
          ? `Route ${Number(p.route_id)} at ARM ${p.arm.toFixed(2)} (${Math.round(p.distance_m)} m from the route)`
          : "Not located on its recorded route within 1,000 ft";
        const gain = p.lineal_gain_m == null ? "unknown" : `${(p.lineal_gain_m / 1609.344).toFixed(2)} miles`;
        culvertLayer.add(
          new Graphic({
            geometry: { type: "point", longitude: f.geometry.coordinates[0], latitude: f.geometry.coordinates[1] },
            symbol: {
              type: "simple-marker",
              style: "triangle",
              size: 9,
              color: p.located ? [13, 148, 136, 0.9] : [156, 163, 175, 0.9],
              outline: { color: "white", width: 0.8 },
            },
            attributes: {
              stream: p.stream_name ?? "Unnamed stream",
              road: p.road_name ?? "not recorded",
              located,
              srmp: p.srmp == null ? "not recorded" : p.srmp.toFixed(2),
              offset: p.srmp_minus_arm == null ? "n/a" : `${p.srmp_minus_arm.toFixed(2)} miles`,
              passable: p.percent_passable == null ? "unknown" : `${p.percent_passable}%`,
              gain,
              site: p.site_num,
            },
            popupTemplate: {
              title: "Fish passage barrier: {stream}",
              content:
                "<b>Road (WSDOT record):</b> {road}<br><b>Located:</b> {located}<br>" +
                "<b>Posted milepost (SRMP):</b> {srmp}<br><b>Milepost minus ARM:</b> {offset}<br>" +
                "<b>Passable to fish:</b> {passable}<br><b>Habitat opened if fixed:</b> {gain}<br>" +
                "<i>WSDOT site {site}</i>",
            },
          }),
        );
      }
    } catch (err) {
      // The map still works without this layer.
    }
  }

  // Magnetic edges from the 1973 aeromagnetic survey. Loaded once, shown all the time.
  async function loadEdges() {
    try {
      const response = await fetch(`${API_URL}/magnetic-edges`);
      if (!response.ok) return;
      const edges = await response.json();
      for (const f of edges.features) {
        const p = f.properties;
        edgeLayer.add(
          new Graphic({
            geometry: { type: "polyline", paths: [f.geometry.coordinates], spatialReference: { wkid: 4326 } },
            symbol: { type: "simple-line", color: [124, 58, 237, 0.85], width: 4 },
            attributes: {
              ...p,
              nearest_fault: p.nearest_fault ?? "none loaded",
              min_km: p.min_km ?? "n/a",
              avg_km: p.avg_km ?? "n/a",
            },
            popupTemplate: {
              title: "Magnetic edge {edge_id}",
              content:
                "<b>Length:</b> {length_km} km<br>" +
                "<b>Edge strength:</b> {mean_gradient_nt_per_km} nT/km<br>" +
                "<b>Nearest mapped fault:</b> {nearest_fault}<br>" +
                "<b>Closest approach:</b> {min_km} km<br>" +
                "<b>Average distance along the edge:</b> {avg_km} km<br>" +
                "<i>Traced from the 1973 USGS aeromagnetic survey (tilt angle = 0).</i>",
            },
          }),
        );
      }
    } catch (err) {
      // The map still works without this layer.
    }
  }

  // Load the magnetic edges only once the API is awake.
  checkHealth().then((ok) => {
    if (ok) {
      loadEdges();
      loadHighways();
      loadCulverts();
      loadCities();
    }
  });
});
