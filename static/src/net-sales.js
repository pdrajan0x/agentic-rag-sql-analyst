(() => {
  let selectedView = "table";

  const currency = new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  });

  function setupChart(container) {
    const canvas = container.querySelector("canvas");
    if (Chart.getChart(canvas)) return;
    const raw = container.querySelector("[data-chart-config]").content.querySelector("script");
    const { cities, prior, current } = JSON.parse(raw.textContent);
    const series = (entry, color) => ({
      label: entry.label,
      data: entry.values.map(Number),
      backgroundColor: color,
      borderRadius: 4,
      maxBarThickness: 44,
    });
    Chart.defaults.color = "#bac2d4";
    new Chart(canvas, {
      type: "bar",
      data: {
        labels: cities,
        datasets: [series(prior, "#94a3b8"), series(current, "#af94ff")],
      },
      options: {
        animation: false,
        maintainAspectRatio: false,
        indexAxis: "y",
        scales: {
          x: { ticks: { callback: value => currency.format(value) } },
          y: { ticks: { callback(value) {
            const label = this.getLabelForValue(value);
            return label.length > 20 ? `${label.slice(0, 19)}…` : label;
          } } },
        },
        plugins: {
          legend: { position: "bottom" },
          tooltip: { callbacks: {
            label: item => `${item.dataset.label}: ${currency.format(item.parsed.x)}`,
          } },
        },
      },
    });
  }

  function update(panel) {
    const table = panel?.querySelector("[data-report-table]");
    const chart = panel?.querySelector("[data-report-chart]");
    if (!table || !chart || !window.Chart) return;
    panel.querySelector(".report-switch").hidden = false;
    const showChart = selectedView === "chart";
    chart.hidden = !showChart;
    table.hidden = showChart;
    panel.querySelectorAll("[data-report-view]").forEach(button => {
      button.setAttribute("aria-pressed", String(button.dataset.reportView === selectedView));
    });
    if (showChart) setupChart(chart);
  }

  function showError(message) {
    const error = document.getElementById("report-error");
    if (!error) return;
    error.textContent = message;
    error.hidden = !message;
  }

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-report-view]");
    if (!button) return;
    selectedView = button.dataset.reportView;
    update(button.closest("#net-sales-panel"));
  });

  document.addEventListener("htmx:beforeRequest", (event) => {
    if (event.detail.elt?.matches(".report-form")) showError("");
  });

  for (const eventName of ["htmx:responseError", "htmx:sendError", "htmx:timeout"]) {
    document.addEventListener(eventName, (event) => {
      if (!event.detail.elt?.matches(".report-form")) return;
      const denied = event.detail.xhr?.status === 403;
      showError(denied
        ? "Report access could not be verified. Reload the page and check your workspace."
        : "The report could not load. Try running it again.");
    });
  }

  document.addEventListener("htmx:beforeCleanupElement", (event) => {
    if (event.detail.elt.id !== "net-sales-panel" || !window.Chart) return;
    const canvas = event.detail.elt.querySelector("canvas");
    if (canvas) Chart.getChart(canvas)?.destroy();
  });

  document.addEventListener("htmx:afterSettle", (event) => {
    const panel = event.detail.elt;
    if (panel.id !== "net-sales-panel") return;
    update(panel);
    (panel.querySelector("[aria-invalid='true']") ?? panel.querySelector("#net-sales-finding"))?.focus();
  });

  update(document.getElementById("net-sales-panel"));
})();
