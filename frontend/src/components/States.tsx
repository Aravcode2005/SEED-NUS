// Loading, empty and error states, reused by every screen.
import type { ReactNode } from "react";
import { Icon, type IconName } from "./Icon";
import { Button } from "./ui";

export function Skeleton({ height = 16, width = "100%", radius }: { height?: number; width?: number | string; radius?: number }) {
  return <span className="skeleton" style={{ height, width, borderRadius: radius }} aria-hidden="true" />;
}

/** A card-shaped placeholder while data loads. */
export function SkeletonCard({ lines = 3, tall }: { lines?: number; tall?: boolean }) {
  return (
    <div className={`card skeleton-card${tall ? " skeleton-card--tall" : ""}`} aria-hidden="true">
      <Skeleton height={20} width="45%" />
      {Array.from({ length: lines }, (_, i) => (
        <Skeleton key={i} height={12} width={`${90 - i * 15}%`} />
      ))}
    </div>
  );
}

export function LoadingScreen({ label = "Loading" }: { label?: string }) {
  return (
    <div className="loading-screen" role="status" aria-label={label}>
      <SkeletonCard lines={2} tall />
      <div className="grid grid--3">
        <SkeletonCard />
        <SkeletonCard />
        <SkeletonCard />
      </div>
    </div>
  );
}

export function EmptyState({ icon, title, body, action }: { icon: IconName; title: string; body?: string; action?: ReactNode }) {
  return (
    <div className="empty">
      <span className="empty__icon">
        <Icon name={icon} size={26} />
      </span>
      <p className="empty__title">{title}</p>
      {body && <p className="empty__body">{body}</p>}
      {action}
    </div>
  );
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="error-state" role="alert">
      <span className="error-state__icon">
        <Icon name="alert" size={22} />
      </span>
      <div>
        <p className="error-state__title">Couldn't load this</p>
        <p className="error-state__body">{message}</p>
      </div>
      {onRetry && (
        <Button variant="secondary" small icon="refresh" onClick={onRetry}>
          Try again
        </Button>
      )}
    </div>
  );
}
