/* AquaPredict Client Helpers: Chart.js + Searchable/Paginated Tables */

document.addEventListener("DOMContentLoaded", () => {
  // Mobile sidebar toggle
  const toggleBtn = document.getElementById("sidebarToggle");
  const sidebar = document.getElementById("aquaSidebar");
  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener("click", () => sidebar.classList.toggle("show"));
  }

  // Initialize searchable & paginated tables
  document.querySelectorAll("[data-aqua-table]").forEach(initSearchableTable);

  // Initialize Admin or Resident charts if containers exist
  const adminChartAnchor = document.getElementById("adminChartsContainer");
  if (adminChartAnchor) {
    loadAdminCharts(adminChartAnchor.dataset.endpoint);
  }

  const residentChartAnchor = document.getElementById("residentChartsContainer");
  if (residentChartAnchor) {
    loadResidentCharts(residentChartAnchor.dataset.endpoint);
  }
});

function initSearchableTable(wrapper) {
  const table = wrapper.querySelector("table");
  if (!table) return;
  const tbody = table.querySelector("tbody");
  if (!tbody) return;

  const allRows = Array.from(tbody.querySelectorAll("tr"));
  const searchInput = wrapper.querySelector("[data-table-search]");
  const pageSize = parseInt(wrapper.dataset.pageSize || "10", 10);
  const pager = wrapper.querySelector("[data-table-pager]");
  let currentPage = 1;

  function getFilteredRows() {
    const q = (searchInput ? searchInput.value : "").trim().toLowerCase();
    if (!q) return allRows;
    return allRows.filter((tr) => tr.textContent.toLowerCase().includes(q));
  }

  function render() {
    const filtered = getFilteredRows();
    const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
    if (currentPage > totalPages) currentPage = totalPages;

    allRows.forEach((tr) => (tr.style.display = "none"));
    const start = (currentPage - 1) * pageSize;
    filtered.slice(start, start + pageSize).forEach((tr) => (tr.style.display = ""));

    if (pager) {
      pager.innerHTML = "";
      const info = document.createElement("span");
      info.className = "small text-muted";
      info.textContent = `Showing ${filtered.length === 0 ? 0 : start + 1}-${Math.min(
        start + pageSize,
        filtered.length
      )} of ${filtered.length}`;
      pager.appendChild(info);

      if (totalPages > 1) {
        const btnGroup = document.createElement("div");
        btnGroup.className = "btn-group btn-group-sm";

        const prevBtn = document.createElement("button");
        prevBtn.type = "button";
        prevBtn.className = "btn btn-outline-primary";
        prevBtn.textContent = "Prev";
        prevBtn.disabled = currentPage <= 1;
        prevBtn.addEventListener("click", () => {
          currentPage--;
          render();
        });

        const nextBtn = document.createElement("button");
        nextBtn.type = "button";
        nextBtn.className = "btn btn-outline-primary";
        nextBtn.textContent = "Next";
        nextBtn.disabled = currentPage >= totalPages;
        nextBtn.addEventListener("click", () => {
          currentPage++;
          render();
        });

        btnGroup.appendChild(prevBtn);
        btnGroup.appendChild(nextBtn);
        pager.appendChild(btnGroup);
      }
    }
  }

  if (searchInput) {
    searchInput.addEventListener("input", () => {
      currentPage = 1;
      render();
    });
  }
  render();
}

function showChartStatus(canvasId, message, isError = false) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const parent = canvas.parentElement;
  let badge = parent.querySelector(".chart-status-msg");
  if (!badge) {
    badge = document.createElement("div");
    badge.className = "chart-status-msg small text-center py-3";
    parent.appendChild(badge);
  }
  badge.className = `chart-status-msg small text-center py-2 ${isError ? "text-danger" : "text-muted"}`;
  badge.textContent = message;
}

function clearChartStatus(canvasId) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const badge = canvas.parentElement.querySelector(".chart-status-msg");
  if (badge) badge.remove();
}

async function loadAdminCharts(endpoint) {
  if (typeof Chart === "undefined") {
    ["dailyTrendChart", "monthlyChart", "actualPredChart", "blockCompChart"].forEach((id) =>
      showChartStatus(id, "Chart.js CDN unavailable; tabular data remains visible below.", true)
    );
    return;
  }

  try {
    const resp = await fetch(endpoint);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();

    renderLineChart("dailyTrendChart", data.daily_trend.labels, [
      { label: "Building Total (L)", data: data.daily_trend.total, borderColor: "#0b4f8a", backgroundColor: "rgba(15,108,189,0.12)", fill: true, tension: 0.25 },
      { label: "Flats Only (L)", data: data.daily_trend.flats, borderColor: "#2490eb", borderDash: [4, 4], tension: 0.25 },
      { label: "Common Areas (L)", data: data.daily_trend.common_area, borderColor: "#48bb78", tension: 0.25 }
    ]);

    renderBarChart("monthlyChart", data.monthly.labels, [
      { label: "Monthly Total (L)", data: data.monthly.values, backgroundColor: "#0f6cbd" }
    ]);

    renderLineChart("actualPredChart", data.actual_vs_predicted.labels, [
      { label: "Actual Building (L)", data: data.actual_vs_predicted.actual, borderColor: "#0b4f8a", tension: 0.2 },
      { label: "Predicted / Forecast (L)", data: data.actual_vs_predicted.predicted, borderColor: "#f59e0b", borderDash: [6, 3], tension: 0.2 }
    ]);

    renderBarChart("blockCompChart", data.block_comparison.labels, [
      { label: "30-Day Total (L)", data: data.block_comparison.totals, backgroundColor: "#1681d9" }
    ]);
  } catch (err) {
    ["dailyTrendChart", "monthlyChart", "actualPredChart", "blockCompChart"].forEach((id) =>
      showChartStatus(id, `Unable to load chart data (${err.message}).`, true)
    );
  }
}

async function loadResidentCharts(endpoint) {
  if (typeof Chart === "undefined") {
    ["residentTrendChart", "residentMonthlyChart"].forEach((id) =>
      showChartStatus(id, "Chart.js CDN unavailable; tabular data remains visible below.", true)
    );
    return;
  }

  try {
    const resp = await fetch(endpoint);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();

    renderLineChart("residentTrendChart", data.trend_and_forecast.labels, [
      { label: "Your Flat Actual (L)", data: data.trend_and_forecast.actual, borderColor: "#0b4f8a", backgroundColor: "rgba(15,108,189,0.12)", fill: true, tension: 0.25 },
      { label: "Anonymous Block Avg (L)", data: data.trend_and_forecast.block_avg, borderColor: "#64748b", borderDash: [5, 5], tension: 0.25 },
      { label: "Predicted / Forecast (L)", data: data.trend_and_forecast.predicted, borderColor: "#f59e0b", tension: 0.25 }
    ]);

    renderBarChart("residentMonthlyChart", data.monthly.labels, [
      { label: "Monthly Flat Use (L)", data: data.monthly.values, backgroundColor: "#0f6cbd" }
    ]);
  } catch (err) {
    ["residentTrendChart", "residentMonthlyChart"].forEach((id) =>
      showChartStatus(id, `Unable to load chart data (${err.message}).`, true)
    );
  }
}

function renderLineChart(canvasId, labels, datasets) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  clearChartStatus(canvasId);
  if (!labels || labels.length === 0) {
    showChartStatus(canvasId, "No reading data available yet for this chart.");
    return;
  }
  new Chart(canvas, {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { position: "top" } },
      scales: { y: { beginAtZero: true } }
    }
  });
}

function renderBarChart(canvasId, labels, datasets) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  clearChartStatus(canvasId);
  if (!labels || labels.length === 0) {
    showChartStatus(canvasId, "No reading data available yet for this chart.");
    return;
  }
  new Chart(canvas, {
    type: "bar",
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { position: "top" } },
      scales: { y: { beginAtZero: true } }
    }
  });
}
