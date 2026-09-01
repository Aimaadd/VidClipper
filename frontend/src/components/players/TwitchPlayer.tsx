"use client";

import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useRef,
} from "react";

import type { PlayerHandle } from "./types";

/* eslint-disable @typescript-eslint/no-explicit-any */
declare global {
  interface Window {
    Twitch?: any;
  }
}

let apiPromise: Promise<void> | null = null;

function loadTwitchApi(): Promise<void> {
  if (window.Twitch?.Player) return Promise.resolve();
  if (!apiPromise) {
    apiPromise = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://player.twitch.tv/js/embed/v1.js";
      script.onload = () => resolve();
      script.onerror = () => reject(new Error("Failed to load Twitch embed"));
      document.head.appendChild(script);
    });
  }
  return apiPromise;
}

interface Props {
  /** Twitch VOD id (digits, with or without the leading "v"). */
  videoId: string;
}

export const TwitchPlayer = forwardRef<PlayerHandle, Props>(
  function TwitchPlayer({ videoId }, ref) {
    const containerRef = useRef<HTMLDivElement>(null);
    const playerRef = useRef<any>(null);

    useImperativeHandle(ref, () => ({
      getCurrentTime: () => playerRef.current?.getCurrentTime?.() ?? 0,
      seekTo: (seconds: number) => playerRef.current?.seek?.(seconds),
    }));

    useEffect(() => {
      let cancelled = false;
      loadTwitchApi().then(() => {
        if (cancelled || !containerRef.current) return;
        containerRef.current.innerHTML = "";
        playerRef.current = new window.Twitch.Player(containerRef.current, {
          video: videoId.replace(/^v/, ""),
          width: "100%",
          height: "100%",
          autoplay: false,
        });
      });
      return () => {
        cancelled = true;
        playerRef.current = null;
      };
    }, [videoId]);

    return (
      <div className="aspect-video w-full overflow-hidden rounded-lg bg-black">
        <div ref={containerRef} className="h-full w-full" />
      </div>
    );
  },
);
