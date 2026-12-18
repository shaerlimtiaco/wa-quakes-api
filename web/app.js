// Puget Sound Hazards Explorer: the front end.
// It calls the wa-quakes-api back end and draws the results on an ArcGIS map.

// Where the API lives. While developing, that's your own computer.
const API_URL = "http://127.0.0.1:8000";

require([
  "esri/Map",
  "esri/views/MapView",
  "esri/layers/GraphicsLayer",
  "esri/Graphic",
  "esri/geometry/Circle",
  "esri/geometry/Point",
], (Map, MapView, GraphicsLayer, Graphic, Circle, Point) => {
  // Two layers: the search circle, and the earthquakes on top of it.
  const searchLayer = new GraphicsLayer({ title: "Search area" });
  const quakeLayer = new GraphicsLayer({ title: "Earthquakes" });

  const map = new Map({ basemap: "osm", layers: [searchLayer, quakeLayer] });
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

  radiusInput.addEventListener("input", () => {
    radiusLabel.textContent = radiusInput.value;
  });

  function setStatus(message, isError = false) {
    statusEl.textContent = message;
    statusEl.classList.toggle("error", isError);
  }

  // On start-up, check that the API is reachable.
  async function checkHealth() {
    try {
      const response = await fetch(`${API_URL}/health`);
      const health = await response.json();
      setStatus(`API connected: ${health.earthquakes} earthquakes loaded. Click the map to search.`);
    } catch (err) {
      setStatus(`Can't reach the API at ${API_URL}. Is it running? (docker compose up -d)`, true);
    }
  }

  // Clicking the map searches around that spot, unless you clicked an earthquake
  // (then its pop-up opens instead).
  view.on("click", async (event) => {
    const hit = await view.hitTest(event, { include: [quakeLayer] });
    if (hit.results.length > 0) return;
    search(event.mapPoint.latitude, event.mapPoint.longitude);
  });

  async function search(lat, lon) {
    const km = Number(radiusInput.value);
    const minMag = magSelect.value;
    const params = new URLSearchParams({ lat: lat.toFixed(5), lon: lon.toFixed(5), km, limit: 200 });
    if (minMag) params.set("min_mag", minMag);

    setStatus("Searching…");
    let data;
    try {
      const response = await fetch(`${API_URL}/earthquakes/near?${params}`);
      if (!response.ok) throw new Error(`the API returned ${response.status}`);
      data = await response.json();
    } catch (err) {
      setStatus(`Search failed: ${err.message}. Is the API running?`, true);
      return;
    }

    drawSearchArea(lat, lon, km);
    const graphics = drawQuakes(data.features);
    listResults(graphics);
    const magText = minMag ? ` at magnitude ${minMag}+` : "";
    setStatus(`${data.count} earthquake${data.count === 1 ? "" : "s"} within ${km} km${magText}.`);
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

  checkHealth();
});
