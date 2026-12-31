const dataNode = document.getElementById("orders-data");
if (dataNode && window.Chart) {
  const series = JSON.parse(dataNode.textContent);
  const color = "#ac93ff";
  const options = { animation: false, maintainAspectRatio: false, plugins: { legend: { display: false } } };
  const line = (key, label, borderColor) => ({
    label, data: series[key], borderColor, borderWidth: 2, pointRadius: 0, tension: 0.32,
  });
  for (const canvas of document.querySelectorAll("[data-series]")) {
    new Chart(canvas, {
      type: "line",
      data: { labels: series.labels, datasets: [
        { ...line(canvas.dataset.series, "", color), fill: true, backgroundColor: "#a78bfa20" },
      ] },
      options: { ...options, events: [], scales: { x: { display: false }, y: { display: false } } },
    });
  }
  const axis = { ticks: { color: "#a0a6b5" }, grid: { color: "#282c36" }, border: { display: false } };
  new Chart(document.getElementById("volume"), {
    type: "line",
    data: { labels: series.labels, datasets: [
      line("orders", "All orders", color),
      { ...line("completed", "Completed", "#c2c8d4"), borderDash: [4, 5] },
    ] },
    options: { ...options, interaction: { intersect: false, mode: "index" },
      scales: { x: { ...axis, grid: { display: false } }, y: { ...axis, ticks: { ...axis.ticks, precision: 0 }, beginAtZero: true } } },
  });
}
