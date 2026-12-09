type MapLibre = typeof import('maplibre-gl');

let loading: Promise<MapLibre> | null = null;

/**
 * Load MapLibre GL with its worker served from an inline Blob URL so federated
 * module hosts do not fail with 404 on relative worker chunk requests.
 */
export function loadMapLibre(): Promise<MapLibre> {
  if (!loading) {
    loading = Promise.all([
      import('maplibre-gl'),
      import('maplibre-gl/dist/maplibre-gl-worker.mjs?raw'),
    ])
      .then(([maplibregl, worker]) => {
        const url = URL.createObjectURL(new Blob([worker.default], { type: 'text/javascript' }));
        maplibregl.setWorkerUrl(url);
        return maplibregl;
      })
      .catch((err) => {
        loading = null;
        throw err;
      });
  }
  return loading;
}
