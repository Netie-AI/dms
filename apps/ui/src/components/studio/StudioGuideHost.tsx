import { useEffect, useLayoutEffect, useState } from "react";
import { createPortal } from "react-dom";
import { useLocation } from "react-router-dom";
import { PipelineIntro } from "@/components/studio/PipelineIntro";
import { StudioTour } from "@/components/studio/StudioTour";
import { useApp } from "@/context/AppContext";
import {
  INTRO_KEY,
  browserStorage,
  onGuide,
  readGuideFlag,
  writeGuideFlag,
} from "@/lib/studioGuide";

/**
 * Studio intro card (portaled into #studio-guide-slot) + spotlight tour.
 * Persistence is localStorage only. No API. Dismissed overlay unmounts.
 */
export function StudioGuideHost() {
  const { pathname } = useLocation();
  const { activeSpace, scopedSourceCount } = useApp();
  const onStudio = pathname === "/studio";
  const [intro, setIntro] = useState(
    () => pathname === "/studio" && !readGuideFlag(INTRO_KEY, browserStorage()),
  );
  const [tour, setTour] = useState(false);
  const [slot, setSlot] = useState<HTMLElement | null>(null);

  useLayoutEffect(() => {
    setSlot(onStudio ? document.getElementById("studio-guide-slot") : null);
  }, [onStudio, intro]);

  useEffect(() => {
    if (!onStudio) return;
    // Keep an explicit replay (Guide from Chat) even if the intro was dismissed.
    setIntro((open) => open || !readGuideFlag(INTRO_KEY, browserStorage()));
  }, [onStudio]);

  useEffect(() => {
    return onGuide((action) => {
      if (action === "intro") {
        setTour(false);
        setIntro(true);
      } else if (action === "tour") {
        setIntro(false);
        setTour(true);
      } else {
        setIntro(false);
        setTour(false);
      }
    });
  }, []);

  const dismissIntro = () => {
    writeGuideFlag(INTRO_KEY, true, browserStorage());
    setIntro(false);
  };

  const closeTour = () => {
    writeGuideFlag(INTRO_KEY, true, browserStorage());
    setTour(false);
  };

  const introCard =
    onStudio && intro && !tour ? (
      <PipelineIntro
        open
        spaceName={activeSpace?.name ?? null}
        sourceCount={scopedSourceCount}
        onDismiss={dismissIntro}
        onStartTour={() => {
          writeGuideFlag(INTRO_KEY, true, browserStorage());
          setIntro(false);
          setTour(true);
        }}
      />
    ) : null;

  return (
    <>
      {introCard && slot ? createPortal(introCard, slot) : null}
      <StudioTour open={tour} onClose={closeTour} />
    </>
  );
}
