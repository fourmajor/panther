// Liquid Glass enhanced Textarea preserving standard form ref/prop contracts.
import * as React from "react";
import { cn } from "../../lib/utils.js";
import { GlassLayer } from "../liquid-glass/glass-layer.tsx";
import { PANTHER_FIELD_OPTICS } from "./glass-theme.js";

export const textareaClasses =
  "ui-input flex min-h-[76px] w-full rounded-2xl border border-white/18 bg-white/8 px-3.5 py-2.5 text-base shadow-sm backdrop-blur-md placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-50 md:text-sm";

const Textarea = React.forwardRef(({ className, glass = true, ...props }, ref) => {
  if (!glass) {
    return <textarea className={cn(textareaClasses, className)} ref={ref} {...props} />;
  }
  return (
    <span
      data-glass-host=""
      className={cn(
        "panther-glass-textarea relative block w-full overflow-visible rounded-2xl border border-white/18 bg-white/8 backdrop-blur-md focus-within:ring-2 focus-within:ring-ring",
        className,
      )}
    >
      <GlassLayer
        material="clear"
        tint={0.56}
        blur={5}
        swell={false}
        pull={false}
        optics={PANTHER_FIELD_OPTICS}
      />
      <textarea
        ref={ref}
        className="ui-input relative z-10 flex min-h-[76px] w-full rounded-2xl border-0 bg-transparent px-3.5 py-2.5 text-base text-foreground shadow-none placeholder:text-muted-foreground focus:outline-none focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 md:text-sm"
        {...props}
      />
    </span>
  );
});
Textarea.displayName = "Textarea";

export { Textarea };
