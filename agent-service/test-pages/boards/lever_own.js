// What a real Lever form does while it is filled (made up after it): it reads the resume and writes what it finds into every box
// that nobody has touched, it searches for a city on a key press and takes the one the mouse goes down on, and it empties the box
// when the user leaves it without choosing.
const q = (s) => document.querySelector(s), touched = new Set();
for (const el of document.querySelectorAll("#application-form input, #application-form textarea, #application-form select")) el.addEventListener("change", () => touched.add(el.name));
const keep = (name, value) => { const el = document.querySelector(`[name="${name}"]`); if (!(touched.has(name) && el.value)) el.value = value; };
q(".visible-resume-upload").insertAdjacentHTML("afterend", '<span class="resume-upload-working" style="display:none">Analyzing resume...</span><span class="resume-upload-success" style="display:none">Success!</span>');
q("#resume-upload-input").addEventListener("change", (e) => {
  q(".filename").textContent = " " + e.target.files[0].name; q(".resume-upload-working").style.display = "inline";
  setTimeout(() => {
    q(".resume-upload-working").style.display = "none"; q(".resume-upload-success").style.display = "inline";
    keep("name", "Name From Resume"); keep("email", "resume@example.com"); keep("phone", "000"); keep("org", "Old Ltd"); keep("selectedLocation", "Pune");
  }, 900);
});
const city = q("#location-input"), box = q(".dropdown-container"), list = q(".dropdown-results"); let timer;
city.addEventListener("input", () => { box.hidden = false; q("#selected-location").value = ""; });
city.addEventListener("keydown", () => { clearTimeout(timer); timer = setTimeout(() => {
  const all = ["Bengaluru, Karnataka, India", "Bangalore Rural, Karnataka, India", "Pune, Maharashtra, India"].filter((c) => c.toLowerCase().startsWith(city.value.slice(0, 4).toLowerCase()));
  list.innerHTML = all.map((c) => `<div class="dropdown-location">${c}</div>`).join("") || '<div class="dropdown-no-results">No location found</div>'; }, 300); });
document.addEventListener("mousedown", (e) => { if (!e.target.classList.contains("dropdown-location")) return; city.value = e.target.textContent; q("#selected-location").value = JSON.stringify({ name: city.value }); list.innerHTML = ""; box.hidden = true; });
city.addEventListener("blur", () => { if (!box.hidden) { city.value = ""; box.hidden = true; list.innerHTML = ""; } });
q("#btn-submit").addEventListener("click", () => { if (q("#application-form").reportValidity()) q("#application-form").submit(); });
