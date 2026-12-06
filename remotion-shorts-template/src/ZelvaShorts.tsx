import React, { useEffect, useMemo, useState } from "react";
import {
  AbsoluteFill,
  Audio,
  CalculateMetadataFunction,
  Composition,
  Easing,
  Img,
  OffthreadVideo,
  Sequence,
  continueRender,
  delayRender,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

export type WordTiming = {
  word: string;
  startMs: number;
  endMs: number;
  confidence?: number;
  shot_id?: number;
  emphasis?: boolean;
};

export type GraphicOverlaySpec = {
  text: string;
  style?: string;
  start_offset_sec?: number;
  duration_sec?: number;
  hide_caption_during?: boolean;
};

export type ShotSpec = {
  shot_id: number;
  type: "i2v" | "static_25d" | string;
  duration_sec: number;
  start_sec?: number;
  end_sec?: number;
  speaker?: string;
  voice_text?: string;
  emphasis_words?: string[];
  camera_motion?:
    | "slow_push_in"
    | "fast_push_in"
    | "fast_zoom_in"
    | "zoom_punch"
    | "impact_shake"
    | "push_in_shake"
    | "pan_left"
    | "pan_right"
    | "slow_pull_out"
    | string;
  transition_out?: "whip_pan_left" | "whip_pan_right" | "match_cut" | "cut" | "none" | string;
  media_src?: string | null;
  image_src?: string | null;
  video_src?: string | null;
  graphic_overlay?: GraphicOverlaySpec | null;
};

export type CaptionStyleSpec = {
  font_family?: string;
  font_size?: number;
  color?: string;
  hero_color?: string;
  stroke_color?: string;
  stroke_width?: number;
  words_per_chunk?: number;
  bottom_offset_px?: number;
  min_cue_ms?: number;
  emphasis_words?: string[];
};

export type StoryboardSpec = {
  project_id?: string;
  width?: number;
  height?: number;
  fps?: number;
  audio?: {
    caption_style?: CaptionStyleSpec;
  };
  timeline?: {
    total_duration_sec?: number;
    total_frames?: number;
  };
  shots: ShotSpec[];
};

export type ZelvaShortsProps = {
  storyboard: StoryboardSpec;
  words: WordTiming[];
  voiceoverSrc?: string | null;
  fontSrc?: string | null;
  fontFamilyName?: string;
  enableGrain?: boolean;
  enableVignette?: boolean;
  vignetteOpacity?: number;
};

const DEFAULT_CAPTION_STYLE: Required<Omit<CaptionStyleSpec, "emphasis_words">> & {
  emphasis_words: string[];
} = {
  font_family:
    '"Montserrat ExtraBold", "Montserrat", "Arial Rounded MT Bold", "Helvetica Neue", Arial, sans-serif',
  font_size: 76,
  color: "#FFE21A",
  hero_color: "#FFE21A",
  stroke_color: "#0A0A0F",
  stroke_width: 8,
  words_per_chunk: 2,
  bottom_offset_px: 420,
  min_cue_ms: 350,
  emphasis_words: [],
};

export const DEFAULT_ZELVA_PROPS: ZelvaShortsProps = {
  storyboard: {
    project_id: "ZelvaShorts_V2_Preview",
    width: 1080,
    height: 1920,
    fps: 30,
    audio: {
      caption_style: DEFAULT_CAPTION_STYLE,
    },
    timeline: {
      total_duration_sec: 6,
      total_frames: 180,
    },
    shots: [
      {
        shot_id: 1,
        type: "static_25d",
        duration_sec: 3,
        start_sec: 0,
        end_sec: 3,
        camera_motion: "zoom_punch",
        transition_out: "whip_pan_left",
        graphic_overlay: {
          text: "7,000 TONS",
          style: "bold_pop_top",
          start_offset_sec: 0.4,
          duration_sec: 1.5,
        },
      },
      {
        shot_id: 2,
        type: "static_25d",
        duration_sec: 3,
        start_sec: 3,
        end_sec: 6,
        camera_motion: "impact_shake",
        transition_out: "none",
        graphic_overlay: {
          text: "$70,000",
          style: "bold_pop_top",
          start_offset_sec: 0.5,
          duration_sec: 1.5,
        },
      },
    ],
  },
  words: [
    { word: "In", startMs: 100, endMs: 300, shot_id: 1 },
    { word: "1925,", startMs: 320, endMs: 820, shot_id: 1 },
    { word: "one", startMs: 880, endMs: 1180, shot_id: 1 },
    { word: "con", startMs: 1200, endMs: 1520, shot_id: 1 },
    { word: "man", startMs: 1540, endMs: 1920, shot_id: 1 },
    { word: "sold", startMs: 3050, endMs: 3450, shot_id: 2 },
    { word: "it", startMs: 3470, endMs: 3720, shot_id: 2 },
    { word: "TWICE.", startMs: 3760, endMs: 4450, shot_id: 2 },
  ],
  voiceoverSrc: null,
  enableGrain: false,
  enableVignette: false,
  vignetteOpacity: 0.08,
};

function resolveSrc(src?: string | null): string | null {
  if (!src) {
    return null;
  }
  if (
    src.startsWith("http://") ||
    src.startsWith("https://") ||
    src.startsWith("data:") ||
    src.startsWith("blob:")
  ) {
    return src;
  }
  return staticFile(src.replace(/^\/+/, ""));
}

type ShotPlacement = {
  shot: ShotSpec;
  fromFrame: number;
  durationInFrames: number;
  startMs: number;
  endMs: number;
  incomingTransition?: string;
};

type CaptionChunk = {
  words: WordTiming[];
  startMs: number;
  endMs: number;
  shotId: number;
  isHero: boolean;
};

function normalizeToken(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9]/g, "");
}

function isHeroAccentWord(word: WordTiming, emphasisSet: Set<string>): boolean {
  if (word.emphasis) {
    return true;
  }
  const raw = word.word.trim();
  const cleaned = raw.replace(/[^A-Za-z0-9$%'-]/g, "");
  if (!cleaned) {
    return false;
  }
  if (/[\d$%]/.test(cleaned)) {
    return true;
  }
  if (cleaned.length >= 3 && cleaned === cleaned.toUpperCase() && /[A-Z]/.test(cleaned)) {
    return true;
  }
  if (emphasisSet.has(normalizeToken(cleaned))) {
    return true;
  }
  return false;
}

function resolveWordShotId(w: WordTiming, placements: ShotPlacement[]): number {
  if (typeof w.shot_id === "number") {
    return w.shot_id;
  }
  const midMs = (w.startMs + w.endMs) / 2;
  for (const p of placements) {
    if (midMs >= p.startMs && midMs <= p.endMs) {
      return p.shot.shot_id;
    }
  }
  return placements[0]?.shot.shot_id ?? 1;
}

function buildCaptionChunks(
  words: WordTiming[],
  placements: ShotPlacement[],
  maxWordsPerChunk: number,
  minCueMs: number,
  globalEmphasisWords: string[]
): CaptionChunk[] {
  // V2: fast-paced 1-2 words per chunk
  const limit = Math.max(1, Math.min(2, maxWordsPerChunk || 2));
  const minDur = Math.max(350, minCueMs || 350);

  const shotBounds = new Map<number, { startMs: number; endMs: number }>();
  const emphasisSet = new Set<string>(globalEmphasisWords.map(normalizeToken));
  for (const p of placements) {
    shotBounds.set(p.shot.shot_id, { startMs: p.startMs, endMs: p.endMs });
    for (const ew of p.shot.emphasis_words || []) {
      emphasisSet.add(normalizeToken(ew));
    }
  }

  const rawChunks: CaptionChunk[] = [];
  let bucket: WordTiming[] = [];
  let bucketShotId = -1;

  const flush = () => {
    if (bucket.length === 0) return;
    rawChunks.push({
      words: bucket,
      startMs: bucket[0].startMs,
      endMs: Math.max(bucket[bucket.length - 1].endMs, bucket[0].startMs + 140),
      shotId: bucketShotId,
      isHero: false,
    });
    bucket = [];
    bucketShotId = -1;
  };

  for (let i = 0; i < words.length; i++) {
    const w = words[i];
    const shotId = resolveWordShotId(w, placements);
    const prev = bucket[bucket.length - 1];

    // Never straddle a scene cut or long pause
    if (bucket.length > 0 && (shotId !== bucketShotId || (prev && w.startMs - prev.endMs > 240))) {
      flush();
    }

    if (isHeroAccentWord(w, emphasisSet)) {
      flush();
      rawChunks.push({
        words: [w],
        startMs: w.startMs,
        endMs: Math.max(w.endMs, w.startMs + 180),
        shotId,
        isHero: true,
      });
      continue;
    }

    bucketShotId = shotId;
    bucket.push(w);

    const trimmed = w.word.trim();
    const endsPunct = /[.!?,;:—…]$/.test(trimmed);
    const totalChars = bucket.reduce((acc, item) => acc + item.word.length, 0);

    if (bucket.length >= limit || endsPunct || totalChars >= 15) {
      flush();
    }
  }
  flush();

  // V2: Merge < 350ms tiny flash fragments into same-shot neighbor (never cross cuts)
  const merged: CaptionChunk[] = [];
  let idx = 0;
  while (idx < rawChunks.length) {
    const cur = rawChunks[idx];
    const dur = cur.endMs - cur.startMs;
    if (dur < minDur && !cur.isHero) {
      const next = rawChunks[idx + 1];
      if (next && !next.isHero && next.shotId === cur.shotId && cur.words.length + next.words.length <= 3) {
        next.words = [...cur.words, ...next.words];
        next.startMs = cur.startMs;
        idx += 1;
        continue;
      }
      const prevChunk = merged[merged.length - 1];
      if (
        prevChunk &&
        !prevChunk.isHero &&
        prevChunk.shotId === cur.shotId &&
        prevChunk.words.length + cur.words.length <= 3
      ) {
        prevChunk.words = [...prevChunk.words, ...cur.words];
        prevChunk.endMs = cur.endMs;
        idx += 1;
        continue;
      }
    }
    merged.push(cur);
    idx += 1;
  }

  // Clamp strictly inside shot bounds & pad any remaining short cue up to >= 350ms without overlap
  for (let i = 0; i < merged.length; i++) {
    const c = merged[i];
    const bounds = shotBounds.get(c.shotId);
    const shotEndMs = bounds ? bounds.endMs : Number.MAX_SAFE_INTEGER;
    const nextStartMs = i + 1 < merged.length ? merged[i + 1].startMs : shotEndMs;
    const maxAllowedEnd = Math.min(shotEndMs, nextStartMs);

    if (c.endMs - c.startMs < minDur) {
      c.endMs = Math.min(maxAllowedEnd, c.startMs + minDur);
    } else if (nextStartMs - c.endMs > 0 && nextStartMs - c.endMs < 90 && merged[i + 1]?.shotId === c.shotId) {
      // Smooth tiny intra-shot flicker gap
      c.endMs = nextStartMs;
    }

    if (c.endMs > shotEndMs) {
      c.endMs = shotEndMs;
    }
  }

  return merged;
}

function overlayCollidesWithChunk(overlayText: string, chunk: CaptionChunk): boolean {
  const overlayTokens = overlayText
    .split(/[\s,/]+/)
    .map(normalizeToken)
    .filter((t) => t.length >= 2);
  if (overlayTokens.length === 0) {
    return false;
  }
  const chunkJoined = chunk.words.map((w) => normalizeToken(w.word)).join(" ");
  const chunkCompact = chunk.words.map((w) => normalizeToken(w.word)).join("");

  for (const tok of overlayTokens) {
    if (chunkJoined.includes(tok) || chunkCompact.includes(tok)) {
      return true;
    }
  }
  // Check common spoken number equivalents (e.g. "$70,000" vs "seventy thousand", "7,000" vs "seven thousand")
  const hasBigDigits = /\d{3,}/.test(overlayText.replace(/,/g, ""));
  if (hasBigDigits && /\b(thousand|million|billion|hundred|dollars|tons|years)\b/i.test(chunk.words.map((w) => w.word).join(" "))) {
    return true;
  }
  return false;
}

const ShotLayer: React.FC<{
  shot: ShotSpec;
  durationInFrames: number;
  incomingTransition?: string;
}> = ({ shot, durationInFrames, incomingTransition }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const progress = interpolate(frame, [0, Math.max(1, durationInFrames - 1)], [0, 1], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  let scale = 1.05;
  let tx = 0;
  let ty = 0;
  let rot = 0;

  const isVideo =
    shot.type === "i2v" &&
    Boolean(shot.video_src || (shot.media_src && /\.(mp4|mov|webm)$/i.test(shot.media_src)));

  if (!isVideo) {
    switch (shot.camera_motion) {
      case "zoom_punch": {
        // V2: Snappy elastic punch-in over first 7 frames + lively residual push
        const punch = spring({
          frame,
          fps,
          config: { damping: 12, stiffness: 260, mass: 0.65 },
        });
        const drift = interpolate(progress, [0, 1], [0, 0.05]);
        scale = interpolate(punch, [0, 1], [1.02, 1.18]) + drift;
        ty = interpolate(punch, [0, 1], [14, -8]);
        break;
      }
      case "impact_shake": {
        // V2: Heavy dramatic impact jolt over first 14 frames
        const joltDecay = interpolate(frame, [0, 4, 14, durationInFrames], [1.0, 0.9, 0.12, 0.0], {
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
        });
        const popScale = interpolate(frame, [0, 4, 16], [1.16, 1.13, 1.07], {
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
          easing: Easing.out(Easing.cubic),
        });
        scale = popScale + interpolate(progress, [0, 1], [0, 0.04]);
        tx = Math.sin(frame * 2.75) * 22 * joltDecay;
        ty = Math.cos(frame * 3.15) * 16 * joltDecay;
        rot = Math.sin(frame * 2.2) * 1.35 * joltDecay;
        break;
      }
      case "slow_push_in":
        scale = interpolate(progress, [0, 1], [1.03, 1.12], {
          easing: Easing.inOut(Easing.quad),
        });
        ty = interpolate(progress, [0, 1], [8, -12]);
        break;
      case "fast_push_in":
        scale = interpolate(progress, [0, 1], [1.04, 1.21], {
          easing: Easing.out(Easing.cubic),
        });
        ty = interpolate(progress, [0, 1], [12, -18], {
          easing: Easing.out(Easing.cubic),
        });
        break;
      case "fast_zoom_in":
        scale = interpolate(progress, [0, 1], [1.02, 1.25], {
          easing: Easing.out(Easing.exp),
        });
        break;
      case "push_in_shake": {
        scale = interpolate(progress, [0, 1], [1.06, 1.18], {
          easing: Easing.out(Easing.quad),
        });
        const shakeDecay = interpolate(frame, [0, 18, durationInFrames], [1, 0.5, 0.2], {
          extrapolateLeft: "clamp",
          extrapolateRight: "clamp",
        });
        tx = Math.sin(frame * 1.95) * 15 * shakeDecay;
        ty = Math.cos(frame * 2.45) * 11 * shakeDecay;
        rot = Math.sin(frame * 1.5) * 0.7 * shakeDecay;
        break;
      }
      case "pan_left":
        scale = 1.17;
        tx = interpolate(progress, [0, 1], [62, -62], {
          easing: Easing.inOut(Easing.sin),
        });
        break;
      case "pan_right":
        scale = 1.17;
        tx = interpolate(progress, [0, 1], [-62, 62], {
          easing: Easing.inOut(Easing.sin),
        });
        break;
      case "slow_pull_out":
        scale = interpolate(progress, [0, 1], [1.16, 1.03], {
          easing: Easing.out(Easing.quad),
        });
        ty = interpolate(progress, [0, 1], [-10, 8]);
        break;
      default:
        scale = interpolate(progress, [0, 1], [1.03, 1.11]);
        break;
    }
  } else {
    scale = interpolate(progress, [0, 1], [1.02, 1.06]);
  }

  // Soft 4-frame whip pan strictly when explicitly specified on transition_out
  const whipFrames = 4;
  let whipX = 0;
  let blurPx = 0;
  let stretchX = 1;

  if (
    (shot.transition_out === "whip_pan_left" || shot.transition_out === "whip_pan_right") &&
    frame >= durationInFrames - whipFrames
  ) {
    const dir = shot.transition_out === "whip_pan_left" ? -1 : 1;
    const tOut = interpolate(
      frame,
      [durationInFrames - whipFrames, durationInFrames - 1],
      [0, 1],
      {
        extrapolateLeft: "clamp",
        extrapolateRight: "clamp",
        easing: Easing.in(Easing.cubic),
      }
    );
    whipX += dir * tOut * 300;
    blurPx = Math.max(blurPx, tOut * 14);
    stretchX = 1 + tOut * 0.1;
  }

  if (
    (incomingTransition === "whip_pan_left" || incomingTransition === "whip_pan_right") &&
    frame < whipFrames
  ) {
    const dir = incomingTransition === "whip_pan_left" ? 1 : -1;
    const tIn = interpolate(frame, [0, whipFrames], [1, 0], {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
      easing: Easing.out(Easing.cubic),
    });
    whipX += dir * tIn * 260;
    blurPx = Math.max(blurPx, tIn * 12);
    stretchX = Math.max(stretchX, 1 + tIn * 0.08);
  }

  if (incomingTransition === "match_cut" && frame < 3) {
    // V2: Razor-sharp kinetic micro-snap on match_cut arrival (zero blur, crisp hard cut)
    const snap = interpolate(frame, [0, 2], [1.038, 1.0], {
      extrapolateLeft: "clamp",
      extrapolateRight: "clamp",
      easing: Easing.out(Easing.quad),
    });
    scale *= snap;
  }

  const videoSrc = resolveSrc(shot.video_src || (isVideo ? shot.media_src : null));
  const imageSrc = resolveSrc(shot.image_src || (!isVideo ? shot.media_src : null));

  const mediaStyle: React.CSSProperties = {
    width: "100%",
    height: "100%",
    objectFit: "cover",
    transform: `translate3d(${tx + whipX}px, ${ty}px, 0) scale(${scale * stretchX}, ${scale}) rotate(${rot}deg)`,
    filter: blurPx > 0.2 ? `blur(${blurPx.toFixed(1)}px)` : undefined,
    transformOrigin: "center center",
  };

  const overlay = shot.graphic_overlay;
  const overlayStartFrame = overlay ? Math.round((overlay.start_offset_sec ?? 0.2) * fps) : 0;
  const overlayDurFrames = overlay
    ? Math.max(12, Math.round((overlay.duration_sec ?? 1.4) * fps))
    : 0;

  return (
    <AbsoluteFill style={{ overflow: "hidden", backgroundColor: "#101828" }}>
      {videoSrc ? (
        <OffthreadVideo src={videoSrc} muted style={mediaStyle} />
      ) : imageSrc ? (
        <Img src={imageSrc} style={mediaStyle} />
      ) : (
        <AbsoluteFill
          style={{
            background: "linear-gradient(160deg, #1E5BFF 0%, #FF5A4E 100%)",
            alignItems: "center",
            justifyContent: "center",
            color: "#FFFDF2",
            fontSize: 42,
            fontWeight: 800,
          }}
        >
          SHOT {shot.shot_id}
        </AbsoluteFill>
      )}

      {overlay && (
        <Sequence from={overlayStartFrame} durationInFrames={overlayDurFrames}>
          <GraphicOverlayPop text={overlay.text} durationInFrames={overlayDurFrames} />
        </Sequence>
      )}
    </AbsoluteFill>
  );
};

const GraphicOverlayPop: React.FC<{
  text: string;
  durationInFrames: number;
}> = ({ text, durationInFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const popIn = spring({
    frame,
    fps,
    config: { damping: 12, stiffness: 250, mass: 0.65 },
  });

  const fadeOut = interpolate(
    frame,
    [Math.max(0, durationInFrames - 5), durationInFrames - 1],
    [1, 0],
    { extrapolateLeft: "clamp", extrapolateRight: "clamp" }
  );

  const scale = interpolate(popIn, [0, 1], [0.48, 1.0]);
  const translateY = interpolate(popIn, [0, 1], [-26, 0]);

  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-start",
        alignItems: "center",
        // V2: Strictly upper 1/3 safe empty zone (never overlaps character eyes/face)
        paddingTop: 215,
        paddingLeft: 72,
        paddingRight: 72,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          opacity: fadeOut,
          transform: `translateY(${translateY}px) scale(${scale}) rotate(-2deg)`,
          background: "linear-gradient(135deg, #FF5A4E 0%, #E6392E 100%)",
          border: "6px solid #0A0A0F",
          borderRadius: 18,
          padding: "12px 28px",
          boxShadow: "7px 8px 0px #0A0A0F, 0 12px 26px rgba(0,0,0,0.34)",
        }}
      >
        <span
          style={{
            fontFamily:
              '"Montserrat ExtraBold", "Montserrat", "Arial Black", "Helvetica Neue", sans-serif',
            // V2: Scaled to ~60% of V1 (56px vs 96px) for clean readability without covering subjects
            fontSize: 56,
            fontWeight: 800,
            letterSpacing: 0.5,
            color: "#FFFDF2",
            WebkitTextStroke: "3px #0A0A0F",
            paintOrder: "stroke fill",
            textShadow: "0 4px 0 #0A0A0F",
            whiteSpace: "nowrap",
          }}
        >
          {text}
        </span>
      </div>
    </AbsoluteFill>
  );
};

const ZelvaCaptions: React.FC<{
  words: WordTiming[];
  placements: ShotPlacement[];
  captionStyle?: CaptionStyleSpec;
}> = ({ words, placements, captionStyle }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const style = { ...DEFAULT_CAPTION_STYLE, ...(captionStyle || {}) };

  const chunks = useMemo(
    () =>
      buildCaptionChunks(
        words,
        placements,
        style.words_per_chunk,
        style.min_cue_ms,
        style.emphasis_words
      ),
    [words, placements, style.words_per_chunk, style.min_cue_ms, style.emphasis_words]
  );

  const nowMs = (frame / fps) * 1000;
  const activeChunk = chunks.find((c) => nowMs >= c.startMs - 20 && nowMs <= c.endMs + 40);

  if (!activeChunk) {
    return null;
  }

  // V2: Suppress bottom caption when an active top graphic_overlay shows overlapping text/numbers
  const activeShotPlacement = placements.find((p) => nowMs >= p.startMs && nowMs <= p.endMs);
  const activeOverlay = activeShotPlacement?.shot.graphic_overlay;
  if (activeShotPlacement && activeOverlay) {
    const ovStartMs = activeShotPlacement.startMs + (activeOverlay.start_offset_sec ?? 0.2) * 1000;
    const ovEndMs = ovStartMs + (activeOverlay.duration_sec ?? 1.4) * 1000;
    if (nowMs >= ovStartMs && nowMs <= ovEndMs) {
      if (activeOverlay.hide_caption_during || overlayCollidesWithChunk(activeOverlay.text, activeChunk)) {
        return null;
      }
    }
  }

  const chunkStartFrame = Math.floor((activeChunk.startMs / 1000) * fps);
  const localFrame = Math.max(0, frame - chunkStartFrame);
  const bounce = spring({
    frame: localFrame,
    fps,
    config: activeChunk.isHero
      ? { damping: 10, stiffness: 300, mass: 0.6 }
      : { damping: 13, stiffness: 270, mass: 0.65 },
  });
  const chunkScale = interpolate(bounce, [0, 1], [0.8, 1.0]);
  const chunkY = interpolate(bounce, [0, 1], [16, 0]);

  const baseFontSize = activeChunk.isHero
    ? Math.round(style.font_size * 1.24)
    : style.font_size;

  return (
    <AbsoluteFill
      style={{
        justifyContent: "flex-end",
        alignItems: "center",
        paddingBottom: style.bottom_offset_px,
        paddingLeft: 84,
        paddingRight: 84,
        pointerEvents: "none",
      }}
    >
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          justifyContent: "center",
          alignItems: "baseline",
          // V2: Explicit wide word spacing (columnGap 24px >= 16px) to permanently eliminate word sticking
          columnGap: 24,
          rowGap: 10,
          transform: `translateY(${chunkY}px) scale(${chunkScale})`,
          textAlign: "center",
          maxWidth: 910,
        }}
      >
        {activeChunk.words.map((w, idx) => {
          const isSpokenNow =
            activeChunk.isHero || (nowMs >= w.startMs - 20 && nowMs <= w.endMs + 40);
          const wordScale = isSpokenNow ? (activeChunk.isHero ? 1.08 : 1.06) : 1.0;
          return (
            <span
              key={`${w.startMs}-${idx}`}
              style={{
                display: "inline-block",
                padding: "0 5px",
                fontFamily: style.font_family,
                fontSize: baseFontSize,
                fontWeight: 800,
                lineHeight: 1.12,
                letterSpacing: 1.2,
                textTransform: "uppercase",
                color: isSpokenNow
                  ? activeChunk.isHero
                    ? style.hero_color
                    : style.color
                  : "#FFFDF4",
                WebkitTextStroke: `${style.stroke_width}px ${style.stroke_color}`,
                paintOrder: "stroke fill",
                textShadow: `0 7px 0 ${style.stroke_color}, 0 11px 22px rgba(0, 0, 0, 0.65)`,
                transform: `scale(${wordScale})`,
              }}
            >
              {w.word}
            </span>
          );
        })}
      </div>
    </AbsoluteFill>
  );
};

const FilmGrainAndVignette: React.FC<{
  enableGrain: boolean;
  enableVignette: boolean;
  vignetteOpacity: number;
}> = ({ enableGrain, enableVignette, vignetteOpacity }) => {
  const frame = useCurrentFrame();
  const seed = (Math.floor(frame / 2) % 24) + 1;
  // V2 hard cap: vignette opacity strictly <= 0.10 to keep frames bright and vibrant
  const safeVignette = Math.max(0, Math.min(0.1, vignetteOpacity));

  if (!enableGrain && (!enableVignette || safeVignette <= 0)) {
    return null;
  }

  return (
    <AbsoluteFill style={{ pointerEvents: "none" }}>
      {enableGrain && (
        <svg
          width="100%"
          height="100%"
          style={{
            position: "absolute",
            inset: 0,
            opacity: 0.03,
            mixBlendMode: "overlay",
          }}
        >
          <filter id={`zelva-grain-${seed}`}>
            <feTurbulence
              type="fractalNoise"
              baseFrequency="0.78"
              numOctaves={2}
              seed={seed}
              stitchTiles="stitch"
            />
            <feColorMatrix type="saturate" values="0" />
          </filter>
          <rect width="100%" height="100%" filter={`url(#zelva-grain-${seed})`} />
        </svg>
      )}
      {enableVignette && safeVignette > 0 && (
        <AbsoluteFill
          style={{
            background: `radial-gradient(ellipse at 50% 48%, rgba(0,0,0,0) 64%, rgba(10,16,32,${safeVignette.toFixed(2)}) 100%)`,
          }}
        />
      )}
    </AbsoluteFill>
  );
};

export const ZelvaShortsTemplate: React.FC<ZelvaShortsProps> = ({
  storyboard,
  words,
  voiceoverSrc,
  fontSrc,
  fontFamilyName = "Montserrat ExtraBold",
  enableGrain = false,
  enableVignette = false,
  vignetteOpacity = 0.08,
}) => {
  const { fps } = useVideoConfig();
  const [fontHandle] = useState<number | null>(() =>
    fontSrc ? delayRender(`Loading font ${fontFamilyName}`) : null
  );

  useEffect(() => {
    if (!fontSrc || fontHandle === null) {
      return;
    }
    const resolvedFontUrl = resolveSrc(fontSrc);
    if (!resolvedFontUrl || typeof FontFace === "undefined") {
      continueRender(fontHandle);
      return;
    }
    const face = new FontFace(fontFamilyName, `url(${resolvedFontUrl})`, {
      weight: "800",
      style: "normal",
    });
    face
      .load()
      .then((loaded) => {
        document.fonts.add(loaded);
        continueRender(fontHandle);
      })
      .catch(() => {
        continueRender(fontHandle);
      });
  }, [fontSrc, fontFamilyName, fontHandle]);

  const shotPlacements = useMemo<ShotPlacement[]>(() => {
    const list: ShotPlacement[] = [];
    let cursorFrame = 0;

    storyboard.shots.forEach((shot, idx) => {
      const fromFrame =
        typeof shot.start_sec === "number" ? Math.round(shot.start_sec * fps) : cursorFrame;
      const nextShot = storyboard.shots[idx + 1];
      let durationInFrames = Math.max(1, Math.round(shot.duration_sec * fps));
      if (nextShot && typeof nextShot.start_sec === "number") {
        const nextFrom = Math.round(nextShot.start_sec * fps);
        durationInFrames = Math.max(1, nextFrom - fromFrame);
      }
      const startMs = (fromFrame / fps) * 1000;
      const endMs = ((fromFrame + durationInFrames) / fps) * 1000;
      list.push({
        shot,
        fromFrame,
        durationInFrames,
        startMs,
        endMs,
        incomingTransition: idx > 0 ? storyboard.shots[idx - 1].transition_out : undefined,
      });
      cursorFrame = fromFrame + durationInFrames;
    });
    return list;
  }, [storyboard.shots, fps]);

  const resolvedAudio = resolveSrc(voiceoverSrc);

  return (
    <AbsoluteFill style={{ backgroundColor: "#101828" }}>
      {shotPlacements.map(({ shot, fromFrame, durationInFrames, incomingTransition }) => (
        <Sequence
          key={shot.shot_id}
          from={fromFrame}
          durationInFrames={durationInFrames}
          name={`Shot_${String(shot.shot_id).padStart(2, "0")}`}
        >
          <ShotLayer
            shot={shot}
            durationInFrames={durationInFrames}
            incomingTransition={incomingTransition}
          />
        </Sequence>
      ))}

      <FilmGrainAndVignette
        enableGrain={enableGrain}
        enableVignette={enableVignette}
        vignetteOpacity={vignetteOpacity}
      />

      <ZelvaCaptions
        words={words || []}
        placements={shotPlacements}
        captionStyle={storyboard.audio?.caption_style}
      />

      {resolvedAudio && <Audio src={resolvedAudio} />}
    </AbsoluteFill>
  );
};

const calculateZelvaMetadata: CalculateMetadataFunction<ZelvaShortsProps> = async ({
  props,
}) => {
  const sb = props.storyboard;
  const fps = sb.fps || 30;
  const width = sb.width || 1080;
  const height = sb.height || 1920;

  let totalSec = sb.timeline?.total_duration_sec;
  if (!totalSec || totalSec <= 0) {
    totalSec = sb.shots.reduce((sum, s) => sum + (Number(s.duration_sec) || 2.5), 0);
  }
  const durationInFrames = Math.max(30, Math.round(totalSec * fps));

  return {
    fps,
    width,
    height,
    durationInFrames,
    props,
  };
};

export const ZelvaShortsComposition: React.FC = () => {
  return (
    <Composition
      id="ZelvaShorts"
      component={ZelvaShortsTemplate}
      durationInFrames={180}
      fps={30}
      width={1080}
      height={1920}
      defaultProps={DEFAULT_ZELVA_PROPS}
      calculateMetadata={calculateZelvaMetadata}
    />
  );
};
