const leaflet = window.L;

function readPoint(lat, lon) {
    if (!lat.trim() || !lon.trim()) return null;
    const point = [Number(lat), Number(lon)];
    return Math.abs(point[0]) <= 90 && Math.abs(point[1]) <= 180 ? point : null;
}

function createMap(container, center, zoom) {
    const map = leaflet.map(container, {scrollWheelZoom: false}).setView(center, zoom);
    leaflet.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        noWrap: true,
        attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
    }).addTo(map);
    return map;
}

if (leaflet) {
    document.querySelectorAll(".saved-report-map").forEach((container) => {
        const details = container.closest(".report");
        const point = readPoint(container.dataset.latitude, container.dataset.longitude);
        if (!point) return;
        let map;
        function showSavedMap() {
            if (!details.open) return;
            if (!map) {
                container.hidden = false;
                map = createMap(container, point, 16);
                leaflet.marker(point, {alt: "Мәселенің орны"}).addTo(map);
            } else {
                map.invalidateSize();
            }
        }
        details.addEventListener("toggle", showSavedMap);
        showSavedMap();
    });
}
