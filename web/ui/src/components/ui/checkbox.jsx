// Liquid Glass Checkbox preserving Radix-style checked/onCheckedChange props.
"use client";

import * as React from "react";
import { Checkbox as LiquidCheckbox } from "../liquid-glass/controls/Checkbox.tsx";
import { cn } from "../../lib/utils.js";

const Checkbox = React.forwardRef(({ className, checked, defaultChecked, onCheckedChange, onChange, disabled, id, name, "aria-label": ariaLabel, ...props }, ref) => (
  <span ref={ref} className={cn("inline-flex shrink-0 items-center", className)} {...props}>
    <LiquidCheckbox
      checked={Boolean(checked ?? defaultChecked)}
      onChange={(next) => {
        onCheckedChange?.(next);
        onChange?.(next);
      }}
      theme="dark"
      color="#e6b75c"
      size="sm"
      disabled={disabled}
      name={name}
      label={ariaLabel}
    />
  </span>
));
Checkbox.displayName = "Checkbox";

export { Checkbox };
