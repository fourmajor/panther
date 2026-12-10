// Liquid Glass enhanced Badge preserving shadcn/ui new-york API.
import * as React from "react";
import { cva } from "class-variance-authority";
import { cn } from "../../lib/utils.js";
import { GlassLayer } from "../liquid-glass/glass-layer.tsx";
import { PANTHER_BUTTON_OPTICS } from "./glass-theme.js";

const badgeVariants = cva(
  "inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold transition-colors focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-2",
  {
    variants: {
      variant: {
        default: "border-primary/40 bg-primary/85 text-primary-foreground shadow-sm",
        secondary: "border-white/15 bg-white/10 text-foreground backdrop-blur-md",
        destructive: "border-destructive/40 bg-destructive/85 text-destructive-foreground shadow-sm",
        outline: "border-white/20 bg-white/8 text-foreground backdrop-blur-md",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  },
);

function Badge({ className, variant = "default", glass = false, children, ...props }) {
  if (!glass) {
    return (
      <div className={cn(badgeVariants({ variant }), className)} {...props}>
        {children}
      </div>
    );
  }
  const tinted = variant === "default" || variant === "destructive";
  return (
    <div data-glass-host="" className={cn(badgeVariants({ variant }), "overflow-visible", className)} {...props}>
      <GlassLayer
        material={tinted ? "tinted" : "clear"}
        tint={tinted ? undefined : 0.42}
        blur={tinted ? 0 : 4}
        swell={false}
        pull={false}
        optics={PANTHER_BUTTON_OPTICS}
      />
      {children}
    </div>
  );
}

export { Badge, badgeVariants };
