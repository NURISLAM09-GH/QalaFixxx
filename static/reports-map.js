if (leaflet) {
    const container = document.querySelector("#reports-map");
    container.hidden = false;
    const map = createMap(container, [48, 67], 5);
    const bounds = leaflet.latLngBounds([]);
    let focusedMarker;

    document.querySelectorAll("#mapped-reports li").forEach((row) => {
        const point = [Number(row.dataset.latitude), Number(row.dataset.longitude)];
        const link = row.querySelector("a");
        const popup = document.createElement("div");
        const address = row.querySelector(".map-report-address").textContent;
        const status = row.closest(".map-status-column").dataset.status;
        popup.append(link.cloneNode(true), document.createElement("br"), `${address} · ${status}`);
        const marker = leaflet.marker(point, {alt: link.textContent}).addTo(map).bindPopup(popup);
        bounds.extend(point);
        if (row.hasAttribute("data-focused")) focusedMarker = marker;
    });

    if (focusedMarker) {
        map.setView(focusedMarker.getLatLng(), 16);
        focusedMarker.openPopup();
    } else if (bounds.isValid()) {
        map.fitBounds(bounds, {padding: [24, 24], maxZoom: 16});
    }
}
