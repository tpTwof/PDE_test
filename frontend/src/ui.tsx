import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";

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

export function Modal({
  title,
  children,
  close,
  wide = false,
}: {
  title: string;
  children: ReactNode;
  close: () => void;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      className={wide ? "wide" : ""}
      onCancel={close}
      onClick={(e) => {
        if (e.target === e.currentTarget) close();
      }}
    >
      <div>
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="icon" aria-label="关闭" onClick={close}>
            <X />
          </button>
        </div>
        <div className="modal-content">{children}</div>
      </div>
    </dialog>
  );
}
