export function Mark({ size = 34 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 40 40"
      fill="none"
      aria-hidden="true"
    >
      <path d="M3 9Q3 6 6 7L17 11V36L5 31Q3 30 3 28Z" fill="#126454" />
      <path d="M20 11L31 4Q33 3 33 6V23L20 31Z" fill="#44A789" />
      <path d="M20 34L37 24V30L20 39Z" fill="#126454" />
    </svg>
  );
}
export function Brand() {
  return (
    <div className="brand">
      <Mark />
      知页
    </div>
  );
}
