// Shape of js/config.js, which scripts/dev-config and scripts/deploy-web generate (it is gitignored because it
// holds the Maps browser key). `settings` is shared/settings.json, copied in unchanged.

export interface Bounds {
  south: number;
  west: number;
  north: number;
  east: number;
}

export interface Settings {
  region: {
    name: string;
    center: { lat: number; lng: number };
    zoom: number;
    bounds: Bounds;
    regionCode: string;
    geocodeComponents: string;
  };
  map: {
    colorScheme: 'DARK' | 'LIGHT' | 'FOLLOW_SYSTEM';
    refreshSeconds: number;
    panPaddingDegrees: number;
  };
  season: { timezone: string; startMonth: number; firstSeason: number };
  limits: {
    noteMaxChars: number;
    notesPerDisplay: number;
    reportDetailsMaxChars: number;
    addressMaxChars: number;
    summaryMaxChars: number;
    geocodeMaxCandidates: number;
    photoContentType: string;
    photoMinBytes: number;
    photoMaxBytes: number;
    photoMaxEdgePx: number;
    photosPerRequest: number;
    approvedPhotosPerDisplay: number;
    requestBodyMaxBytes: number;
    nearbyDuplicateMeters: number;
  };
  reports: { reasons: string[] };
}

export interface AppConfig {
  /** "/api" when deployed; the dev CloudFront URL for local work. */
  apiBase: string;
  stage: string;
  mapsKey: string;
  mapId: string;
  settings: Settings;
}

export const config: Readonly<AppConfig>;
