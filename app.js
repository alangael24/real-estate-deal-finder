const STORAGE_KEY = "real-estate-deal-finder:v1";
const MAX_RENDER_ROWS = 500;

const sampleProperties = [
  {
    zpid: "demo-1",
    address: "1248 N Keystone Ave, Indianapolis, IN 46201",
    price: 119000,
    zestimate: 205000,
    rentZestimate: 1650,
    beds: 3,
    baths: 2,
    sqft: 1420,
    latitude: 39.7853,
    longitude: -86.1217,
    status: "For sale",
    daysOnMarket: 42,
    url: "https://www.zillow.com/",
    notes: "Needs roof check and kitchen refresh."
  },
  {
    zpid: "demo-2",
    address: "315 S Rural St, Indianapolis, IN 46201",
    price: 164900,
    zestimate: 212000,
    rentZestimate: 1725,
    beds: 4,
    baths: 2,
    sqft: 1760,
    latitude: 39.7619,
    longitude: -86.1166,
    status: "For sale",
    daysOnMarket: 18,
    url: "https://www.zillow.com/"
  },
  {
    zpid: "demo-3",
    address: "842 Eastern Ave, Indianapolis, IN 46201",
    price: 93500,
    zestimate: 151000,
    rentZestimate: 1280,
    beds: 2,
    baths: 1,
    sqft: 980,
    latitude: 39.7631,
    longitude: -86.1037,
    status: "For sale",
    daysOnMarket: 77,
    url: "https://www.zillow.com/"
  }
];

let properties = [];
let editingId = null;
let storageWarningShown = false;

const els = {
  fileInput: document.querySelector("#fileInput"),
  sampleBtn: document.querySelector("#sampleBtn"),
  exportCsvBtn: document.querySelector("#exportCsvBtn"),
  exportJsonBtn: document.querySelector("#exportJsonBtn"),
  addPropertyBtn: document.querySelector("#addPropertyBtn"),
  clearBtn: document.querySelector("#clearBtn"),
  searchInput: document.querySelector("#searchInput"),
  resultMeta: document.querySelector("#resultMeta"),
  propertyRows: document.querySelector("#propertyRows"),
  emptyState: document.querySelector("#emptyState"),
  summaryGrid: document.querySelector("#summaryGrid"),
  dialog: document.querySelector("#propertyDialog"),
  form: document.querySelector("#propertyForm"),
  dialogTitle: document.querySelector("#dialogTitle")
};

const settingIds = [
  "strategy",
  "useComps",
  "compRadiusMiles",
  "compSqftTolerancePct",
  "compMinCount",
  "compMaxCount",
  "compMinPrice",
  "arvBump",
  "maxOfferPct",
  "repairPerSqft",
  "buyClosingPct",
  "sellClosingPct",
  "agentPct",
  "holdMonths",
  "holdMonthly",
  "downPct",
  "aprPct",
  "pointsPct",
  "loanYears",
  "vacancyPct",
  "managementPct",
  "taxInsuranceMonthly",
  "maintenancePct"
];

function money(value) {
  if (!Number.isFinite(value)) return "-";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0
  }).format(value);
}

function pct(value) {
  if (!Number.isFinite(value)) return "-";
  return `${value.toFixed(1)}%`;
}

function num(value) {
  if (value === null || value === undefined || value === "") return 0;
  if (typeof value === "number") return Number.isFinite(value) ? value : 0;
  const match = String(value).match(/[-+]?\d[\d,]*(?:\.\d+)?/);
  const parsed = match ? Number(match[0].replaceAll(",", "")) : Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value));
}

function uid() {
  return `p-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function settings() {
  const data = {};
  for (const id of settingIds) {
    const el = document.querySelector(`#${id}`);
    data[id] = el.type === "number" ? num(el.value) : el.value;
  }
  return data;
}

function saveState() {
  const payload = {
    properties,
    settings: Object.fromEntries(settingIds.map((id) => [id, document.querySelector(`#${id}`).value]))
  };
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
  } catch (error) {
    console.warn("Could not persist dashboard state.", error);
    try {
      localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({
          properties: [],
          settings: payload.settings,
          storageSkipped: true
        })
      );
    } catch {
      // Ignore secondary storage failures; the current in-memory session still works.
    }
    if (!storageWarningShown) {
      storageWarningShown = true;
      alert("El dataset es demasiado grande para guardarlo en el navegador. Se mantiene cargado en esta sesion, pero tendras que importarlo de nuevo si recargas.");
    }
  }
}

function loadState() {
  const raw = localStorage.getItem(STORAGE_KEY);
  if (!raw) return;
  try {
    const data = JSON.parse(raw);
    properties = Array.isArray(data.properties)
      ? data.properties.map((property, index) => normalizeImportedProperty(property, index))
      : [];
    if (data.settings) {
      for (const id of settingIds) {
        if (data.settings[id] !== undefined) {
          document.querySelector(`#${id}`).value = data.settings[id];
        }
      }
    }
  } catch {
    properties = [];
  }
}

function monthlyPayment(principal, annualRatePct, years) {
  if (principal <= 0) return 0;
  const months = Math.max(1, years * 12);
  const monthlyRate = annualRatePct / 100 / 12;
  if (monthlyRate <= 0) return principal / months;
  return principal * (monthlyRate * Math.pow(1 + monthlyRate, months)) / (Math.pow(1 + monthlyRate, months) - 1);
}

function median(values) {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

function distanceMiles(a, b) {
  const lat1 = num(a.latitude);
  const lon1 = num(a.longitude);
  const lat2 = num(b.latitude);
  const lon2 = num(b.longitude);
  if (!lat1 || !lon1 || !lat2 || !lon2) return Number.POSITIVE_INFINITY;

  const toRad = (degrees) => degrees * Math.PI / 180;
  const earthMiles = 3958.8;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const rLat1 = toRad(lat1);
  const rLat2 = toRad(lat2);
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(rLat1) * Math.cos(rLat2) * Math.sin(dLon / 2) ** 2;
  return 2 * earthMiles * Math.asin(Math.sqrt(h));
}

function sameProperty(a, b) {
  if (a === b) return true;
  if (a.id && b.id && String(a.id) === String(b.id)) return true;
  if (a.zpid && b.zpid && String(a.zpid) === String(b.zpid)) return true;
  return false;
}

function propertyZip(property) {
  return String(property.address || "").match(/\b\d{5}\b/)?.[0] || "";
}

function compCellKey(lat, lon, cellSize) {
  return `${Math.floor(lat / cellSize)}:${Math.floor(lon / cellSize)}`;
}

function buildCompIndex(pool, cellSize = 0.1) {
  const cells = new Map();
  const zip = new Map();

  for (const property of pool) {
    const lat = num(property.latitude);
    const lon = num(property.longitude);
    if (lat && lon) {
      const key = compCellKey(lat, lon, cellSize);
      if (!cells.has(key)) cells.set(key, []);
      cells.get(key).push(property);
    }

    const zipCode = propertyZip(property);
    if (zipCode) {
      if (!zip.has(zipCode)) zip.set(zipCode, []);
      zip.get(zipCode).push(property);
    }
  }

  return { cells, zip, cellSize };
}

function indexedCompPool(target, s, pool, index) {
  if (!index) return pool;

  const lat = num(target.latitude);
  const lon = num(target.longitude);
  if (!lat || !lon) {
    return index.zip.get(propertyZip(target)) || pool;
  }

  const radius = Math.max(0.1, s.compRadiusMiles);
  const cellRadius = Math.ceil(radius / (index.cellSize * 69)) + 1;
  const baseLat = Math.floor(lat / index.cellSize);
  const baseLon = Math.floor(lon / index.cellSize);
  const result = [];

  for (let dLat = -cellRadius; dLat <= cellRadius; dLat += 1) {
    for (let dLon = -cellRadius; dLon <= cellRadius; dLon += 1) {
      const key = `${baseLat + dLat}:${baseLon + dLon}`;
      const cell = index.cells.get(key);
      if (cell) result.push(...cell);
    }
  }

  return result.length ? result : pool;
}

function compCandidates(target, s, pool = properties, index = null) {
  const targetSqft = num(target.sqft);
  const targetBeds = num(target.beds);
  const targetBaths = num(target.baths);
  const targetZip = propertyZip(target);
  const radius = Math.max(0.1, s.compRadiusMiles);
  const sqftTolerance = Math.max(0.05, s.compSqftTolerancePct / 100);
  const candidatePool = indexedCompPool(target, s, pool, index);

  return candidatePool
    .filter((candidate) => {
      if (sameProperty(target, candidate)) return false;
      const price = num(candidate.price);
      const sqft = num(candidate.sqft);
      if (price < s.compMinPrice || sqft <= 0) return false;
      if (price / sqft < 15 || price / sqft > 650) return false;
      if (targetSqft > 0 && Math.abs(sqft - targetSqft) / targetSqft > sqftTolerance) return false;
      if (targetBeds > 0 && num(candidate.beds) > 0 && Math.abs(num(candidate.beds) - targetBeds) > 1) return false;
      if (targetBaths > 0 && num(candidate.baths) > 0 && Math.abs(num(candidate.baths) - targetBaths) > 1.5) return false;

      const distance = distanceMiles(target, candidate);
      if (Number.isFinite(distance)) return distance <= radius;
      return targetZip && propertyZip(candidate) === targetZip;
    })
    .map((candidate) => ({
      property: candidate,
      distance: distanceMiles(target, candidate),
      ppsf: num(candidate.price) / num(candidate.sqft)
    }))
    .sort((a, b) => {
      const aDistance = Number.isFinite(a.distance) ? a.distance : 999;
      const bDistance = Number.isFinite(b.distance) ? b.distance : 999;
      return aDistance - bDistance || Math.abs(a.ppsf - b.ppsf);
    });
}

function compArv(property, s, pool = properties, index = null) {
  const sqft = num(property.sqft);
  if (s.useComps !== "yes" || sqft <= 0) {
    return { arv: 0, comps: [], medianPpsf: 0, source: "" };
  }

  const comps = compCandidates(property, s, pool, index).slice(0, Math.max(s.compMinCount, s.compMaxCount));
  if (comps.length < s.compMinCount) {
    return { arv: 0, comps, medianPpsf: 0, source: "not-enough-comps" };
  }

  const medianPpsf = median(comps.map((comp) => comp.ppsf));
  return {
    arv: sqft * medianPpsf,
    comps,
    medianPpsf,
    source: "comps"
  };
}

function analyzeProperty(property, s, pool = properties, index = null) {
  const ask = num(property.price);
  const sqft = num(property.sqft);
  const arvFallback = ask > 0 ? ask * (1 + s.arvBump / 100) : 0;
  const comps = compArv(property, s, pool, index);
  const zestimate = num(property.arv) || num(property.zestimate);
  const arv = comps.arv || zestimate || arvFallback;
  const arvSource = comps.arv ? "comps" : zestimate ? "zestimate" : "fallback";
  const rent = num(property.rent) || num(property.rentZestimate);
  const repairs = num(property.repairs) || (sqft > 0 ? sqft * s.repairPerSqft : ask * 0.12);
  const buyClosing = ask * s.buyClosingPct / 100;
  const sellClosing = arv * (s.sellClosingPct + s.agentPct) / 100;
  const loanAmount = ask * Math.max(0, 1 - s.downPct / 100);
  const points = loanAmount * s.pointsPct / 100;
  const interestCarry = loanAmount * s.aprPct / 100 / 12 * s.holdMonths;
  const holding = s.holdMonthly * s.holdMonths + interestCarry;
  const allIn = ask + repairs + buyClosing + points + holding;
  const flipProfit = arv - ask - repairs - buyClosing - sellClosing - points - holding;
  const cashNeeded = ask * s.downPct / 100 + repairs + buyClosing + points + holding;
  const flipRoi = cashNeeded > 0 ? flipProfit / cashNeeded * 100 : 0;
  const mao = arv * s.maxOfferPct / 100 - repairs;
  const maoSpread = mao - ask;
  const rentRatio = ask > 0 ? rent / ask * 100 : 0;

  const grossRent = rent * 12;
  const vacancy = rent * s.vacancyPct / 100;
  const management = rent * s.managementPct / 100;
  const maintenance = rent * s.maintenancePct / 100;
  const noiMonthly = rent - vacancy - management - maintenance - s.taxInsuranceMonthly;
  const capRate = allIn > 0 ? noiMonthly * 12 / allIn * 100 : 0;
  const debtService = monthlyPayment(loanAmount, s.aprPct, s.loanYears);
  const cashflow = noiMonthly - debtService;
  const cashOnCash = cashNeeded > 0 ? cashflow * 12 / cashNeeded * 100 : 0;

  const flipScore = clamp(
    (flipProfit > 0 ? Math.min(35, flipProfit / Math.max(arv, 1) * 220) : Math.max(-25, flipProfit / 2500)) +
      Math.min(25, Math.max(0, flipRoi) * 1.05) +
      (maoSpread > 0 ? Math.min(25, maoSpread / Math.max(ask, 1) * 180) : Math.max(-20, maoSpread / 2500)) +
      Math.min(10, Math.max(0, rentRatio - 0.7) * 12) +
      (num(property.daysOnMarket) >= 35 ? 5 : 0),
    0,
    100
  );

  const rentalScore = clamp(
    Math.min(35, Math.max(0, capRate - 4) * 6) +
      Math.min(25, Math.max(0, cashOnCash) * 1.25) +
      Math.min(25, Math.max(0, rentRatio - 0.65) * 20) +
      (maoSpread > 0 ? Math.min(15, maoSpread / Math.max(ask, 1) * 120) : 0),
    0,
    100
  );

  const score = s.strategy === "rental" ? rentalScore : flipScore;

  return {
    ask,
    arv,
    rent,
    repairs,
    buyClosing,
    sellClosing,
    points,
    holding,
    allIn,
    flipProfit,
    cashNeeded,
    flipRoi,
    mao,
    maoSpread,
    rentRatio,
    grossRent,
    noiMonthly,
    capRate,
    cashflow,
    cashOnCash,
    arvSource,
    compsCount: comps.comps.length,
    compsUsed: comps.arv ? comps.comps.length : 0,
    compsMedianPpsf: comps.medianPpsf,
    score: Math.round(score)
  };
}

function scoreClass(score) {
  if (score >= 75) return "good";
  if (score >= 50) return "watch";
  return "bad";
}

function normalizeImportedProperty(raw, index) {
  const zpid = raw.zpid ? String(raw.zpid) : "";
  const id = String(raw.id || zpid || uid());
  return {
    id,
    zpid,
    address: raw.address || raw.streetAddress || `Propiedad ${index + 1}`,
    price: num(raw.price || raw.unformattedPrice || raw.listPrice),
    zestimate: num(raw.zestimate || raw.arv),
    rentZestimate: num(raw.rentZestimate || raw.rent),
    beds: num(raw.beds || raw.bedrooms),
    baths: num(raw.baths || raw.bathrooms),
    sqft: num(raw.sqft || raw.area || raw.livingArea),
    lotArea: raw.lotArea || raw.lotAreaString || "",
    status: raw.status || raw.statusText || "",
    daysOnMarket: num(raw.daysOnMarket || raw.daysOnZillow),
    url: raw.url || raw.detailUrl || "",
    brokerName: raw.brokerName || "",
    latitude: num(raw.latitude || raw.lat),
    longitude: num(raw.longitude || raw.lng || raw.lon),
    repairs: num(raw.repairs),
    notes: raw.notes || ""
  };
}

function importProperties(data) {
  const incoming = Array.isArray(data) ? data : data.properties;
  if (!Array.isArray(incoming)) {
    alert("El archivo no tiene una lista de propiedades.");
    return;
  }

  const byKey = new Map(properties.map((property) => [property.zpid || property.id, property]));
  incoming.forEach((raw, index) => {
    const property = normalizeImportedProperty(raw, index);
    const key = property.zpid || property.id;
    byKey.set(key, { ...(byKey.get(key) || {}), ...property });
  });
  properties = [...byKey.values()];
  saveState();
  render();
}

function filteredAnalyzed() {
  const s = settings();
  const query = els.searchInput.value.trim().toLowerCase();
  const compIndex = s.useComps === "yes" ? buildCompIndex(properties) : null;
  return properties
    .map((property) => ({ property, analysis: analyzeProperty(property, s, properties, compIndex) }))
    .filter(({ property }) => {
      if (!query) return true;
      return [property.address, property.status, property.brokerName, property.notes]
        .join(" ")
        .toLowerCase()
        .includes(query);
    })
    .sort((a, b) => b.analysis.score - a.analysis.score || b.analysis.flipProfit - a.analysis.flipProfit);
}

function renderSummary(rows) {
  const total = rows.length;
  const strong = rows.filter(({ analysis }) => analysis.score >= 75).length;
  const withComps = rows.filter(({ analysis }) => analysis.arvSource === "comps").length;
  const best = rows[0]?.analysis.score || 0;
  const bestProfit = rows.reduce((max, row) => Math.max(max, row.analysis.flipProfit), Number.NEGATIVE_INFINITY);
  const metrics = [
    ["Propiedades", total.toLocaleString("en-US")],
    ["Deals fuertes", strong.toLocaleString("en-US")],
    ["ARV por comps", withComps.toLocaleString("en-US")],
    ["Mejor score", best.toString()],
    ["Mejor profit", Number.isFinite(bestProfit) ? money(bestProfit) : "-"]
  ];

  els.summaryGrid.innerHTML = metrics
    .map(([label, value]) => `<div class="metric"><span>${label}</span><strong>${value}</strong></div>`)
    .join("");
}

function renderRows(rows, totalRows) {
  els.resultMeta.textContent = totalRows > rows.length
    ? `Mostrando los mejores ${rows.length.toLocaleString("en-US")} de ${totalRows.toLocaleString("en-US")} resultados. CSV/JSON exporta todo.`
    : `${totalRows.toLocaleString("en-US")} resultados.`;

  els.propertyRows.innerHTML = rows
    .map(({ property, analysis }) => {
      const meta = [
        property.beds ? `${property.beds} bd` : "",
        property.baths ? `${property.baths} ba` : "",
        property.sqft ? `${Number(property.sqft).toLocaleString("en-US")} sqft` : "",
        property.daysOnMarket ? `${property.daysOnMarket} DOM` : "",
        property.status || ""
      ].filter(Boolean);
      const profitClass = analysis.flipProfit >= 0 ? "money-positive" : "money-negative";
      const cashClass = analysis.cashflow >= 0 ? "money-positive" : "money-negative";
      const compsLabel = analysis.arvSource === "comps"
        ? `${analysis.compsUsed} @ ${money(analysis.compsMedianPpsf)}/sf`
        : `${analysis.compsCount} found`;
      return `
        <tr>
          <td><span class="score ${scoreClass(analysis.score)}">${analysis.score}</span></td>
          <td>
            <div class="property-title">${escapeHtml(property.address)}</div>
            <div class="property-meta">
              ${meta.map((item) => `<span>${escapeHtml(String(item))}</span>`).join("")}
              ${property.url ? `<a href="${escapeAttr(property.url)}" target="_blank" rel="noreferrer">Zillow</a>` : ""}
            </div>
          </td>
          <td>${money(analysis.ask)}</td>
          <td>
            <strong>${money(analysis.arv)}</strong>
            <div class="cell-note">${escapeHtml(analysis.arvSource)}</div>
          </td>
          <td>${escapeHtml(compsLabel)}</td>
          <td>${money(analysis.repairs)}</td>
          <td class="${profitClass}">${money(analysis.flipProfit)}</td>
          <td>${pct(analysis.flipRoi)}</td>
          <td>${money(analysis.rent)}</td>
          <td>${pct(analysis.capRate)}</td>
          <td class="${cashClass}">${money(analysis.cashflow)}</td>
          <td>${money(analysis.mao)}</td>
          <td>
            <div class="row-actions">
              <button class="icon-btn" type="button" title="Editar" data-action="edit" data-id="${escapeAttr(property.id)}">E</button>
              <button class="icon-btn" type="button" title="Eliminar" data-action="delete" data-id="${escapeAttr(property.id)}">-</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");
  els.emptyState.style.display = rows.length ? "none" : "block";
}

function render() {
  const rows = filteredAnalyzed();
  renderSummary(rows);
  renderRows(rows.slice(0, MAX_RENDER_ROWS), rows.length);
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function escapeAttr(value) {
  return escapeHtml(value);
}

function openForm(property = null) {
  editingId = property?.id || null;
  els.dialogTitle.textContent = property ? "Editar propiedad" : "Añadir propiedad";
  const defaults = property || {};
  const fields = ["address", "price", "zestimate", "rentZestimate", "sqft", "beds", "baths", "repairs", "url", "notes"];
  fields.forEach((field) => {
    els.form.elements[field].value = defaults[field] || "";
  });
  els.dialog.showModal();
}

function formDataToProperty() {
  const data = Object.fromEntries(new FormData(els.form).entries());
  const existing = editingId ? properties.find((item) => item.id === editingId) : null;
  return normalizeImportedProperty(
    {
      id: editingId || uid(),
      zpid: existing?.zpid || "",
      latitude: existing?.latitude || 0,
      longitude: existing?.longitude || 0,
      ...data
    },
    properties.length
  );
}

function download(filename, content, mime) {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

function exportJson() {
  const payload = {
    generatedAt: new Date().toISOString(),
    properties
  };
  download("deal-finder-properties.json", JSON.stringify(payload, null, 2), "application/json");
}

function exportCsv() {
  const rows = filteredAnalyzed();
  const headers = [
    "score",
    "address",
    "ask",
    "arv",
    "arvSource",
    "compsUsed",
    "compsMedianPpsf",
    "rehab",
    "profit",
    "roi",
    "rent",
    "capRate",
    "cashflow",
    "mao",
    "url",
    "notes"
  ];
  const lines = [headers.join(",")];
  for (const { property, analysis } of rows) {
    const values = [
      analysis.score,
      property.address,
      analysis.ask,
      analysis.arv,
      analysis.arvSource,
      analysis.compsUsed,
      analysis.compsMedianPpsf,
      analysis.repairs,
      analysis.flipProfit,
      analysis.flipRoi,
      analysis.rent,
      analysis.capRate,
      analysis.cashflow,
      analysis.mao,
      property.url || "",
      property.notes || ""
    ];
    lines.push(values.map(csvCell).join(","));
  }
  download("deal-finder-analysis.csv", lines.join("\n"), "text/csv");
}

function csvCell(value) {
  const text = String(value ?? "");
  if (/[",\n]/.test(text)) {
    return `"${text.replaceAll('"', '""')}"`;
  }
  return text;
}

els.fileInput.addEventListener("change", () => {
  const file = els.fileInput.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = () => {
    try {
      importProperties(JSON.parse(reader.result));
    } catch (error) {
      alert(`No pude leer JSON: ${error.message}`);
    }
  };
  reader.readAsText(file);
  els.fileInput.value = "";
});

els.sampleBtn.addEventListener("click", () => importProperties(sampleProperties));
els.exportCsvBtn.addEventListener("click", exportCsv);
els.exportJsonBtn.addEventListener("click", exportJson);
els.addPropertyBtn.addEventListener("click", () => openForm());
els.searchInput.addEventListener("input", render);

els.clearBtn.addEventListener("click", () => {
  if (!confirm("¿Limpiar todas las propiedades?")) return;
  properties = [];
  saveState();
  render();
});

els.propertyRows.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const id = button.dataset.id;
  const action = button.dataset.action;
  const property = properties.find((item) => item.id === id);
  if (action === "edit" && property) {
    openForm(property);
  }
  if (action === "delete") {
    properties = properties.filter((item) => item.id !== id);
    saveState();
    render();
  }
});

els.form.addEventListener("submit", (event) => {
  if (event.submitter?.value === "cancel") return;
  event.preventDefault();
  const property = formDataToProperty();
  if (editingId) {
    properties = properties.map((item) => (item.id === editingId ? { ...item, ...property } : item));
  } else {
    properties.push(property);
  }
  saveState();
  render();
  els.dialog.close();
});

for (const id of settingIds) {
  document.querySelector(`#${id}`).addEventListener("input", () => {
    saveState();
    render();
  });
}

loadState();
render();
