import { useEffect, useRef, useState } from "react";
import type { PlaylistItem } from "./daemon";

/**
 * Full-screen poster/video loop.
 * - Images advance on a timer with a slow Ken Burns zoom; videos advance when they end.
 * - The outgoing slide stays underneath while the new one fades in (no flash to black).
 * - A thin progress line and slide dots show what's coming.
 * - Videos play with their sound while `sound` is on (off during a conversation, so the
 *   agent's microphone doesn't hear them); the outgoing slide is always silent.
 */
export function Slideshow({ items, sound = false }: { items: PlaylistItem[]; sound?: boolean }) {
  const [index, setIndex] = useState(0);
  const [prev, setPrev] = useState<PlaylistItem | null>(null);
  const [videoProgress, setVideoProgress] = useState(0);
  const count = items.length;
  const item = count ? items[index % count] : null;

  const next = () => {
    if (!count) return;
    setPrev(item);
    setVideoProgress(0);
    setIndex((i) => (i + 1) % count);
  };

  useEffect(() => {
    if (!item || item.type !== "image" || count < 2) return;
    const timer = setTimeout(next, (item.durationSeconds ?? 8) * 1000);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item?.id, count]);

  // Drop the outgoing layer once the crossfade is done.
  useEffect(() => {
    if (!prev) return;
    const timer = setTimeout(() => setPrev(null), 1200);
    return () => clearTimeout(timer);
  }, [prev]);

  if (!item) return null;
  const seconds = item.durationSeconds ?? 8;

  return (
    <div className="slideshow">
      {prev && prev.id !== item.id && <Slide item={prev} className="slide slide--out" />}
      <Slide
        key={item.id}
        item={item}
        className="slide slide--in"
        style={{ "--slide-seconds": `${seconds}s` } as React.CSSProperties}
        loop={count === 1}
        sound={sound}
        onEnded={next}
        onError={next}
        onTimeUpdate={(p) => setVideoProgress(p)}
      />

      {count > 1 && (
        <div className="slideshow__meta">
          <div className="slideshow__dots">
            {items.map((it, i) => (
              <span key={it.id} data-active={i === index % count} />
            ))}
          </div>
          <div className="slideshow__progress">
            {item.type === "image" ? (
              <span key={item.id} className="slideshow__bar" style={{ animationDuration: `${seconds}s` }} />
            ) : (
              <span className="slideshow__bar slideshow__bar--video" style={{ width: `${videoProgress * 100}%` }} />
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function Slide({
  item,
  className,
  style,
  loop,
  sound = false,
  onEnded,
  onError,
  onTimeUpdate,
}: {
  item: PlaylistItem;
  className: string;
  style?: React.CSSProperties;
  loop?: boolean;
  sound?: boolean;
  onEnded?: () => void;
  onError?: () => void;
  onTimeUpdate?: (progress: number) => void;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  // Toggle the sound on the playing element (no restart), e.g. when a conversation starts.
  useEffect(() => {
    const v = videoRef.current;
    if (!v) return;
    v.muted = !sound;
    // Unmuting can make the browser pause it on some policies: keep it running.
    if (v.paused) v.play().catch(() => {});
  }, [sound]);

  if (item.type === "image") {
    return (
      <div className={className} style={style}>
        {/* Blurred copy fills the letterbox bars so posters of any shape look intentional. */}
        <img className="slide__backdrop" src={item.url} alt="" aria-hidden />
        <img className="slide__media slide__media--kenburns" src={item.url} alt="" onError={onError} />
      </div>
    );
  }
  return (
    <div className={className} style={style}>
      <video
        className="slide__media"
        ref={videoRef}
        src={item.url}
        autoPlay
        muted={!sound}
        playsInline
        loop={loop}
        onEnded={onEnded}
        onError={onError}
        onTimeUpdate={(e) => {
          const v = e.currentTarget;
          if (v.duration) onTimeUpdate?.(v.currentTime / v.duration);
        }}
      />
    </div>
  );
}
