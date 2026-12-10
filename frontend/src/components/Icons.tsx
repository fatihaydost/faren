import type { ReactNode } from "react";

export interface IconProps {
  readonly className?: string;
  readonly size?: number;
}

interface IconSvgProps extends IconProps {
  readonly children: ReactNode;
}

function IconSvg({ className, size = 16, children }: IconSvgProps) {
  const mergedClass =
    className !== undefined && className.trim().length > 0
      ? `i ${className.trim()}`
      : "i";

  return (
    <svg
      className={mergedClass}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

export function CheckCircleIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M8.5 12.5l2.5 2.5 4.5-5" />
    </IconSvg>
  );
}

export function AlertTriangleIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M12 3.8 2.6 20h18.8z" />
      <path d="M12 10v4.5" />
      <path d="M12 17.2h.01" />
    </IconSvg>
  );
}

export function AlertOctagonIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <polygon points="7.86 3 16.14 3 21 7.86 21 16.14 16.14 21 7.86 21 3 16.14 3 7.86 7.86 3" />
      <path d="M12 8v4.5" />
      <path d="M12 16h.01" />
    </IconSvg>
  );
}

export function ClockIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7.5V12l3 2" />
    </IconSvg>
  );
}

export function RefreshIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M20 12a8 8 0 1 1-2.4-5.7" />
      <path d="M20 4v5h-5" />
    </IconSvg>
  );
}

export function SearchIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="11" cy="11" r="6.5" />
      <path d="M20 20l-4.2-4.2" />
    </IconSvg>
  );
}

export function ExternalLinkIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M14 4h6v6" />
      <path d="M20 4l-9 9" />
      <path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5" />
    </IconSvg>
  );
}

export function ChevronDownIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M6 9l6 6 6-6" />
    </IconSvg>
  );
}

export function ArrowRightIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M5 12h14" />
      <path d="M13 6l6 6-6 6" />
    </IconSvg>
  );
}

export function MinusCircleIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="12" cy="12" r="9" />
      <path d="M8 12h8" />
    </IconSvg>
  );
}

export function LayersIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M12 3 3 8l9 5 9-5z" />
      <path d="M3 13l9 5 9-5" />
    </IconSvg>
  );
}

export function FlagIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M5 21V4" />
      <path d="M5 4h11l-2 4 2 4H5" />
    </IconSvg>
  );
}

export function InboxIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M3 13h5l1.5 3h5l1.5-3h5" />
      <path d="M5.5 5h13L21 13v6H3v-6z" />
    </IconSvg>
  );
}

export function WifiOffIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M3 3l18 18" />
      <path d="M5 12.6a10 10 0 0 1 4.3-2.4" />
      <path d="M14.7 10.2A10 10 0 0 1 19 12.6" />
      <path d="M8.5 16a5 5 0 0 1 7 0" />
      <path d="M12 19.5h.01" />
    </IconSvg>
  );
}

export function PlusIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M12 5v14" />
      <path d="M5 12h14" />
    </IconSvg>
  );
}

export function CompassIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <circle cx="12" cy="12" r="9" />
      <polygon points="15.8 8.2 13.7 13.7 8.2 15.8 10.3 10.3 15.8 8.2" />
    </IconSvg>
  );
}

export function ShieldCheckIcon(props: IconProps) {
  return (
    <IconSvg {...props}>
      <path d="M12 3 5 6v6c0 4.5 3 7.8 7 9 4-1.2 7-4.5 7-9V6l-7-3z" />
      <path d="M9 12.2l2 2 4-4.2" />
    </IconSvg>
  );
}
