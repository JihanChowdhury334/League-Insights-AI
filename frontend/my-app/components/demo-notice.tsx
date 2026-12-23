import { isDemoPlayer } from "@/lib/demo";

/** Says plainly that the sample player is not a real one. */
export function DemoNotice({ player }: { player: { gameName: string; tagLine: string } | null | undefined }) {
  if (!player || !isDemoPlayer(player.gameName, player.tagLine)) return null;
  return (
    <p
      role="note"
      className="mx-auto max-w-2xl rounded-lg border border-yellow-500/30 bg-yellow-500/10 px-4 py-2 text-center text-sm text-yellow-200"
    >
      Sample data. This player and their games are made up. The numbers are worked out by the same
      code that analyses real players, and the recap is a written example, not AI output.
    </p>
  );
}
