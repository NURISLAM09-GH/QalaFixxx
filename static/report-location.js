const locationPanel = document.querySelector("#report-location");
const latitude = locationPanel.querySelector("[name=latitude]");
const longitude = locationPanel.querySelector("[name=longitude]");
const locate = document.querySelector("#locate-report");
const clearLocation = document.querySelector("#clear-location");
const locationStatus = document.querySelector("#location-status");
const pickLocation = document.querySelector("#pick-report-location");
const locationPicker = document.querySelector("#location-picker");
let pickerMap;
let pickerMarker;

function selectPoint(lat, lon) {
    latitude.value = lat.toFixed(5);
    longitude.value = lon.toFixed(5);
    showLocation();
}

function showLocation() {
    clearLocation.hidden = !latitude.value && !longitude.value;
    locationStatus.textContent = clearLocation.hidden
        ? ""
        : `Координаттар: ${latitude.value}, ${longitude.value}`;
    if (!pickerMap) return;
    const point = readPoint(latitude.value, longitude.value);
    if (point) {
        if (pickerMarker) pickerMarker.setLatLng(point);
        else pickerMarker = leaflet.marker(point, {alt: "Таңдалған орын"}).addTo(pickerMap);
    } else if (pickerMarker) {
        pickerMarker.remove();
        pickerMarker = null;
    }
}

locationPanel.hidden = false;
locate.hidden = !navigator.geolocation || !window.isSecureContext;
showLocation();

if (leaflet) {
    pickLocation.hidden = false;
    pickLocation.addEventListener("click", () => {
        locationPicker.hidden = !locationPicker.hidden;
        pickLocation.setAttribute("aria-expanded", String(!locationPicker.hidden));
        if (locationPicker.hidden) return;
        if (!pickerMap) {
            const point = readPoint(latitude.value, longitude.value);
            pickerMap = createMap(document.querySelector("#location-map"), point || [48, 67], point ? 16 : 5);
            pickerMap.on("click", ({latlng}) => {
                const {lat, lng} = latlng.wrap();
                selectPoint(lat, lng);
            });
            showLocation();
        }
        pickerMap.invalidateSize();
    });
    document.querySelector("#use-map-center").addEventListener("click", () => {
        const {lat, lng} = pickerMap.getCenter().wrap();
        selectPoint(lat, lng);
    });

}

locate.addEventListener("click", () => {
    locate.disabled = true;
    clearLocation.disabled = true;
    locationStatus.textContent = "Орналасқан жер анықталуда…";
    navigator.geolocation.getCurrentPosition(({coords}) => {
        selectPoint(coords.latitude, coords.longitude);
        if (pickerMap) pickerMap.setView([coords.latitude, coords.longitude], 16);
        locate.disabled = false;
        clearLocation.disabled = false;
    }, () => {
        locate.disabled = false;
        clearLocation.disabled = false;
        showLocation();
        locationStatus.textContent += " Орналасқан жерді анықтау мүмкін болмады. Мекенжайды қолмен енгізе аласыз.";
    }, {timeout: 10000});
});

clearLocation.addEventListener("click", () => {
    latitude.value = "";
    longitude.value = "";
    showLocation();
});
