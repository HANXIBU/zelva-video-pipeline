import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

export type ShortsProps = {
  badge: string;
  headline: string;
  subline: string;
};

export const DEFAULT_SHORTS_PROPS: ShortsProps = {
  badge: "REMOTION SHORTS · 9:16 · 60FPS",
  headline: "Automated US Shorts Engine Ready",
  subline: "1080×1920 · H.264 + yuv420p · Safe-Zone Layout",
};

export const ShortsTemplate: React.FC<ShortsProps> = ({
  badge,
  headline,
  subline,
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  const enter = spring({
    frame,
    fps,
    config: { damping: 16, stiffness: 120 },
  });

  const subEnter = spring({
    frame: Math.max(0, frame - 12),
    fps,
    config: { damping: 18, stiffness: 110 },
  });

  const progress = interpolate(frame, [0, durationInFrames - 1], [0, 100], {
    extrapolateLeft: "clamp",
    extrapolateRight: "clamp",
  });

  const titleTranslateY = interpolate(enter, [0, 1], [56, 0]);
  const subTranslateY = interpolate(subEnter, [0, 1], [36, 0]);

  return (
    <AbsoluteFill
      style={{
        background:
          "radial-gradient(circle at 20% 20%, #1d4ed8 0%, #0f172a 48%, #020617 100%)",
        color: "#f8fafc",
        fontFamily:
          '-apple-system, BlinkMacSystemFont, "SF Pro Display", "Helvetica Neue", Arial, sans-serif',
        // Respect TikTok / Reels / Shorts safe area (avoid bottom caption & right action icons)
        paddingTop: 180,
        paddingBottom: 340,
        paddingLeft: 84,
        paddingRight: 140,
        justifyContent: "space-between",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 16,
          opacity: enter,
        }}
      >
        <div
          style={{
            width: 16,
            height: 16,
            borderRadius: 999,
            backgroundColor: "#38bdf8",
            boxShadow: "0 0 24px rgba(56, 189, 248, 0.85)",
          }}
        />
        <span
          style={{
            fontSize: 30,
            fontWeight: 700,
            letterSpacing: 3,
            color: "#bae6fd",
          }}
        >
          {badge}
        </span>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 36 }}>
        <h1
          style={{
            margin: 0,
            fontSize: 96,
            lineHeight: 1.08,
            fontWeight: 800,
            letterSpacing: -2,
            opacity: enter,
            transform: `translateY(${titleTranslateY}px)`,
          }}
        >
          {headline}
        </h1>
        <p
          style={{
            margin: 0,
            fontSize: 42,
            lineHeight: 1.35,
            fontWeight: 500,
            color: "#cbd5e1",
            opacity: subEnter,
            transform: `translateY(${subTranslateY}px)`,
          }}
        >
          {subline}
        </p>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
        <div
          style={{
            width: "100%",
            height: 12,
            borderRadius: 999,
            backgroundColor: "rgba(148, 163, 184, 0.25)",
            overflow: "hidden",
          }}
        >
          <div
            style={{
              width: `${progress}%`,
              height: "100%",
              borderRadius: 999,
              background: "linear-gradient(90deg, #38bdf8 0%, #818cf8 100%)",
            }}
          />
        </div>
        <div
          style={{
            fontSize: 28,
            color: "#94a3b8",
            fontVariantNumeric: "tabular-nums",
          }}
        >
          Frame {frame} / {durationInFrames} · {fps}fps
        </div>
      </div>
    </AbsoluteFill>
  );
};

export const ShortsComposition: React.FC = () => {
  return (
    <Composition
      id="ShortsDemo"
      component={ShortsTemplate}
      durationInFrames={180}
      fps={60}
      width={1080}
      height={1920}
      defaultProps={DEFAULT_SHORTS_PROPS}
    />
  );
};
