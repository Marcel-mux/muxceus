/** Distinct angular C-aperture mark for Ceus (paired with Muxceus's Crosshair palette). */
export function CeusMark({ size = 24 }: { size?: number }) {
  return (
    <svg
      className="ceus-mark"
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      aria-hidden="true"
    >
      <path
        d="M23.5 8.5 19.5 4.5H10.5L4.5 10.5V21.5L10.5 27.5H19.5L23.5 23.5 20.3 20.3 17.6 23H12.4L9 19.6V12.4L12.4 9H17.6L20.3 11.7Z"
        fill="currentColor"
      />
      <path
        d="M22.5 12.2 27.2 16 22.5 19.8 18.7 16Z"
        fill="currentColor"
      />
    </svg>
  );
}
