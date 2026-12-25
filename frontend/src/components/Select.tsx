import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { Check, ChevronDown } from "lucide-react";

export interface SelectOption {
  value: string;
  label: string;
}

export function Select({
  id,
  name,
  value,
  onChange,
  options,
  placeholder = "请选择",
  ariaLabel,
  required,
  disabled,
  size = "md",
  icon,
  className = "",
}: {
  id?: string;
  name?: string;
  value: string;
  onChange: (value: string) => void;
  options: SelectOption[];
  placeholder?: string;
  ariaLabel?: string;
  required?: boolean;
  disabled?: boolean;
  size?: "sm" | "md";
  icon?: ReactNode;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const [menuStyle, setMenuStyle] = useState<{
    top: number;
    left: number;
    width: number;
    maxHeight: number;
  }>();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const listId = useId();

  const selected = options.find((o) => o.value === value);

  function updatePosition() {
    const el = triggerRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const spaceBelow = window.innerHeight - rect.bottom - 12;
    const spaceAbove = rect.top - 12;
    const desired = Math.min(260, options.length * 38 + 14);
    const openUp = spaceBelow < Math.min(desired, 160) && spaceAbove > spaceBelow;
    const maxHeight = Math.max(120, Math.min(260, openUp ? spaceAbove : spaceBelow));
    const top = openUp
      ? Math.max(12, rect.top - Math.min(desired, maxHeight) - 6)
      : rect.bottom + 6;
    setMenuStyle({
      top,
      left: rect.left,
      width: Math.max(rect.width, 148),
      maxHeight,
    });
  }

  useEffect(() => {
    if (!open) return;
    updatePosition();
    function onPointerDown(e: MouseEvent) {
      const target = e.target as Node;
      if (
        triggerRef.current?.contains(target) ||
        menuRef.current?.contains(target)
      ) {
        return;
      }
      setOpen(false);
    }
    function onKeyDown(e: globalThis.KeyboardEvent) {
      if (e.key === "Escape") {
        e.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    }
    function onReposition() {
      updatePosition();
    }
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("resize", onReposition);
    window.addEventListener("scroll", onReposition, true);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("resize", onReposition);
      window.removeEventListener("scroll", onReposition, true);
    };
  }, [open, options.length]);

  function handleTriggerKeyDown(e: KeyboardEvent<HTMLButtonElement>) {
    if (disabled) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!open) {
        setOpen(true);
        return;
      }
      const idx = options.findIndex((o) => o.value === value);
      const next =
        e.key === "ArrowDown"
          ? Math.min(options.length - 1, idx + 1)
          : Math.max(0, idx - 1);
      if (options[next]) onChange(options[next].value);
    } else if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      setOpen((prev) => !prev);
    }
  }

  return (
    <div
      className={`cSelect ${size}${open ? " open" : ""}${className ? ` ${className}` : ""}`}
    >
      {name && (
        <input
          type="hidden"
          name={name}
          value={value}
          required={required}
          readOnly
        />
      )}
      <button
        ref={triggerRef}
        id={id}
        type="button"
        className="cSelectTrigger"
        disabled={disabled}
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        onClick={() => setOpen((prev) => !prev)}
        onKeyDown={handleTriggerKeyDown}
      >
        {icon && <span className="cSelectIcon">{icon}</span>}
        <span className={`cSelectValue${selected ? "" : " placeholder"}`}>
          {selected ? selected.label : placeholder}
        </span>
        <ChevronDown size={16} className="cSelectChevron" />
      </button>
      {open && menuStyle && (
        <div
          ref={menuRef}
          id={listId}
          role="listbox"
          aria-label={ariaLabel}
          className="cSelectMenu"
          style={{
            top: menuStyle.top,
            left: menuStyle.left,
            minWidth: menuStyle.width,
            maxHeight: menuStyle.maxHeight,
          }}
        >
          {options.map((opt) => {
            const active = opt.value === value;
            return (
              <button
                key={opt.value}
                type="button"
                role="option"
                aria-selected={active}
                className={`cSelectOption${active ? " active" : ""}`}
                onClick={() => {
                  onChange(opt.value);
                  setOpen(false);
                  triggerRef.current?.focus();
                }}
              >
                <span>{opt.label}</span>
                {active && <Check size={15} />}
              </button>
            );
          })}
          {!options.length && <div className="cSelectEmpty">暂无可选项</div>}
        </div>
      )}
    </div>
  );
}
