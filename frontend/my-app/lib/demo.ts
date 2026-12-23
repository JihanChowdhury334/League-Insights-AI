import type { GenerateRecapResponse, GetStatsResponse, GetTimelineStatsResponse } from "./types";

/**
 * A made-up player whose results ship with the site, so every page can be seen
 * without a Riot key, a database or the backend running. The numbers come from
 * the backend's real analytics code: see backend/scripts/build_demo.py.
 */
export const DEMO_PLAYER = { gameName: "Sample Player", tagLine: "DEMO" };

export interface DemoData {
  stats: GetStatsResponse;
  timeline: GetTimelineStatsResponse;
  recap: GenerateRecapResponse;
}

export function isDemoPlayer(gameName: string, tagLine: string): boolean {
  return (
    gameName.toLowerCase() === DEMO_PLAYER.gameName.toLowerCase() &&
    tagLine.toLowerCase() === DEMO_PLAYER.tagLine.toLowerCase()
  );
}

/** Loaded on demand so that other visitors do not download it. */
export async function loadDemo(): Promise<DemoData> {
  return (await import("./demo-data.json")).default;
}
