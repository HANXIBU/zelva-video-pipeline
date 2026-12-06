import React from "react";
import {
  AbsoluteFill,
  Composition,
  interpolate,
  spring,
  useCurrentFrame,
  useVideoConfig,
} from "remotion";

export type LandscapeProps = {
  badge: string;
  headline: string;
  subline: string;
};

export const DEFAULT_LANDSCAPE_PROPS: LandscapeProps = {
  badge: "REMOTION LANDSCAPE · 16:9 · 60FPS",
  headline: "Automated YouTube 16:9 Engine Ready",
  subline: "1920×1080 · H.264 + yuv420p · Broadcast Safe Layout",
};

export const LandscapeTemplate: React.FC<LandscapeProps> = ({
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

  const titleTranslateY = interpolate(enter, [0, 1], [44, 0]);
  const subTranslateY = interpolate(subEnter, [0, 1], [28, 0]);

  return (
    <AbsoluteFill
      style={{
        background:
          "radial-gradient(circle at 18% 22%, #1d4ed8 0%, #0f172a 48%, #020617 100%)",
        color: "#f8fafc",
        fontFamily:
          '-apple-system, BlinkMacSystemFont, "SF Pro Display", "Helvetica Neue", Arial, sans-serif',
        // Respect 16:9 YouTube title-safe margins
        paddingTop: 96,
        paddingBottom: 96,
        paddingLeft: 128,
        paddingRight: 128,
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
            width: 14,
            height: 14,
            borderRadius: 999,
            backgroundColor: "#38bdf8",
            boxShadow: "0 0 22px rgba(56, 189, 248, 0.85)",
          }}
        />
        <span
          style={{
            fontSize: 28,
            fontWeight: 700,
            letterSpacing: 3,
            color: "#bae6fd",
          }}
        >
          {badge}
        </span>
      </div>

      <div
        style={{
          display: "flex",
          flexDirection: "column",
          gap: 28,
          maxWidth: 1520,
        }}
      >
        <h1
          style={{
            margin: 0,
            fontSize: 92,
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
            fontSize: 40,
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

      <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        <div
          style={{
            width: "100%",
            height: 10,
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
            fontSize: 26,
            color: "#94a3b8",
            fontVariantNumeric: "tabular-nums",
          }}
        >
          Frame {frame} / {durationInFrames} · {fps}fps · 1920×1080
        </div>
      </div>
    </AbsoluteFill>
  );
};

export const LandscapeComposition: React.FC = () => {
  return (
    <Composition
      id="LandscapeDemo"
      component={LandscapeTemplate}
      durationInFrames={180}
      fps={60}
      width={1920}
      height={1080}
      defaultProps={DEFAULT_LANDSCAPE_PROPS}
    />
  );
};
