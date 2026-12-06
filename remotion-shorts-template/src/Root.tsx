import React from "react";
import { ShortsComposition } from "./Composition";
import { LandscapeComposition } from "./LandscapeComposition";
import { ZelvaShortsComposition } from "./ZelvaShorts";

export const RemotionRoot: React.FC = () => {
  return (
    <>
      <ShortsComposition />
      <LandscapeComposition />
      <ZelvaShortsComposition />
    </>
  );
};
