export function Mark() {
  return (
    <svg
      className="mark"
      viewBox="0 0 44 38"
      fill="currentColor"
      aria-hidden="true"
    >
      <path d="M1 4h10l10 14 10-14h11L26 26v8h-9v-8z" />
      <path d="M16 4h10l-5 7z" opacity=".56" />
    </svg>
  );
}
export function Brand() {
  return (
    <div className="brand">
      <Mark />
      渝兴汽车
    </div>
  );
}
