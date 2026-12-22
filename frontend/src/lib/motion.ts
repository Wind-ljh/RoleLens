/**
 * Centralized framer-motion presets for restrained Jobright × Linear transitions.
 */
import type { Transition, Variants } from "framer-motion";

export const EASE_OUT_EXPO: [number, number, number, number] = [0.22, 1, 0.36, 1];

export const SPRING_DRAWER: Transition = {
  type: "spring",
  stiffness: 360,
  damping: 36,
  mass: 0.9,
};

export const SPRING_SNAPPY: Transition = {
  type: "spring",
  stiffness: 480,
  damping: 34,
};

export const STAGGER_DELAY_S = 0.025;

export const feedCardVariants: Variants = {
  hidden: { opacity: 0, y: 12 },
  visible: (index: number) => ({
    opacity: 1,
    y: 0,
    transition: {
      duration: 0.3,
      delay: Math.min(index, 12) * STAGGER_DELAY_S,
      ease: EASE_OUT_EXPO,
    },
  }),
  exit: {
    opacity: 0,
    scale: 0.98,
    height: 0,
    marginBottom: 0,
    transition: { duration: 0.24, ease: EASE_OUT_EXPO },
  },
};

export const onboardingSlideVariants: Variants = {
  enter: (direction: number) => ({
    opacity: 0,
    x: direction >= 0 ? 32 : -32,
  }),
  center: {
    opacity: 1,
    x: 0,
    transition: { duration: 0.32, ease: EASE_OUT_EXPO },
  },
  exit: (direction: number) => ({
    opacity: 0,
    x: direction >= 0 ? -32 : 32,
    transition: { duration: 0.22, ease: EASE_OUT_EXPO },
  }),
};
