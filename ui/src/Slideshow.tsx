import { useEffect, useState } from "react";
import type { PlaylistItem } from "./daemon";

/** Full-screen poster/video loop. Images advance on a timer, videos when they end. */
export function Slideshow({ items }: { items: PlaylistItem[] }) {
  const [index, setIndex] = useState(0);
  const count = items.length;
  const safeIndex = count ? index % count : 0;
  const item = count ? items[safeIndex] : null;

  const next = () => setIndex((i) => (count ? (i + 1) % count : 0));

  useEffect(() => {
    if (!item || item.type !== "image" || count < 2) return;
    const timer = setTimeout(next, (item.durationSeconds ?? 8) * 1000);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item?.id, count]);

  if (!item) {
    return (
      <div className="slideshow slideshow--empty">
        <p>ยังไม่มีโปสเตอร์</p>
        <p className="muted">วางไฟล์ภาพหรือวิดีโอในโฟลเดอร์ media ของหุ่นยนต์</p>
      </div>
    );
  }

  return (
    <div className="slideshow">
      {/* key forces a fresh element (and fade-in) per slide */}
      {item.type === "image" ? (
        <img key={item.id} className="slide" src={item.url} alt="" onError={next} />
      ) : (
        <video
          key={item.id}
          className="slide"
          src={item.url}
          autoPlay
          muted
          playsInline
          loop={count === 1}
          onEnded={next}
          onError={next}
        />
      )}
    </div>
  );
}
