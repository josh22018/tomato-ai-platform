// Shows the numbers of the hovered time slot. The listener is on the document because
// HTMX replaces the chart on every refresh.
document.addEventListener("mouseover", (event) => {
  const plot = event.target.closest(".plot");
  if (!plot) return;
  const slot = event.target.closest(".slot");
  const tip = plot.querySelector(".tip");
  tip.hidden = !slot;
  if (!slot) return;
  tip.textContent = slot.dataset.tip;
  const box = plot.getBoundingClientRect();
  const slotBox = slot.getBoundingClientRect();
  const middle = slotBox.left + slotBox.width / 2 - box.left;
  tip.style.left = Math.min(Math.max(middle, 60), box.width - 60) + "px";
});
document.addEventListener("mouseout", (event) => {
  const plot = event.target.closest(".plot");
  if (plot && !plot.contains(event.relatedTarget)) plot.querySelector(".tip").hidden = true;
});
