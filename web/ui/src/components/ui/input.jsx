// Liquid Glass enhanced Input & Textarea preserving standard form ref/prop contracts.
import * as React from "react";
import { cn } from "../../lib/utils.js";
import { GlassLayer } from "../liquid-glass/glass-layer.tsx";
import { PANTHER_FIELD_OPTICS } from "./glass-theme.js";

export const inputClasses =
  "ui-input flex h-10 w-full rounded-full border border-white/18 bg-white/8 px-4 py-1 text-base shadow-sm backdrop-blur-md transition-colors file:border-0 file:bg-transparent file:text-sm file:font-medium file:text-foreground placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 md:text-sm";

const Input = React.forwardRef(({ className, type, glass = true, ...props }, ref) => {
  if (!glass || type === "file" || type === "hidden") {
    return <input type={type} className={cn(inputClasses, type === "file" && "rounded-2xl py-2", className)} ref={ref} {...props} />;
  }
  return (
    <span
      data-glass-host=""
      className={cn(
        "panther-glass-input relative inline-flex h-10 w-full items-center overflow-visible rounded-full border border-white/18 bg-white/8 backdrop-blur-md focus-within:ring-2 focus-within:ring-ring",
        className,
      )}
    >
      <GlassLayer
        material="clear"
        tint={0.56}
        blur={4}
        swell={false}
        pull={false}
        optics={PANTHER_FIELD_OPTICS}
      />
      <input
        type={type}
        ref={ref}
        className="ui-input relative z-10 h-full w-full min-w-0 rounded-full border-0 bg-transparent px-4 py-1 text-base text-foreground shadow-none placeholder:text-muted-foreground focus:outline-none focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm"
        {...props}
      />
    </span>
  );
});
Input.displayName = "Input";

export { Input };
