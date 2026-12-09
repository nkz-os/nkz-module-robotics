import maplibreCss from 'maplibre-gl/dist/maplibre-gl.css?inline';

const MARKER = 'maplibre';

/** Injects MapLibre CSS once per document (the platform host does not ship it). */
export function injectMapCss(doc: Document = document): void {
  if (doc.querySelector(`style[data-nkz-robotics="${MARKER}"]`)) return;
  const style = doc.createElement('style');
  style.setAttribute('data-nkz-robotics', MARKER);
  style.textContent = maplibreCss;
  doc.head.appendChild(style);
}
