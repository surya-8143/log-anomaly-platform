/** The page that plays a recording (ADR 0111): replay.html loads this, not src/main.tsx. */
import { createRoot } from "react-dom/client";
import recordingUrl from "../../replay/recording.json?url";
import { Bar } from "./bar";
import { install, keepFresh, keepPlace } from "./install";
import { Player } from "./player";
import { fromFile, type RecordingFile } from "./recording";
import { storyOf } from "./story";
import "../index.css";
import "./replay.css";

const recording = fromFile((await (await fetch(recordingUrl)).json()) as RecordingFile);
const player = new Player(recording);
keepPlace(player, recording);
install(recording, player);

// The dashboard as it is everywhere, now that the recording answers it.
await import("@/main");
const { router } = await import("@/router");
keepFresh(player);

const bar = document.getElementById("bar");
if (bar === null) throw new Error("replay.html has no #bar");
createRoot(bar).render(
  <Bar
    player={player}
    story={storyOf(recording)}
    open={(path) => void router.navigate(path)}
    again={() => {
      player.jump(player.start);
      location.assign(import.meta.env.BASE_URL);
    }}
  />,
);
