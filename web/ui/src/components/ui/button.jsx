// Liquid Glass enhanced Button preserving the shadcn/ui new-york API and Radix Slot support.
import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva } from "class-variance-authority";
import { cn } from "../../lib/utils.js";
import { GlassLayer } from "../liquid-glass/glass-layer.tsx";
import { PANTHER_ACCENT_OPTICS, PANTHER_BUTTON_OPTICS, PANTHER_CARD_OPTICS } from "./glass-theme.js";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-full text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        default: "ui-button-primary bg-[#e6b75c] text-[#1c1406] font-semibold shadow-md hover:bg-[#eec36e]",
        destructive: "bg-[#c9473e] text-white font-semibold shadow-md hover:bg-[#d8574d]",
        outline: "border border-white/20 bg-white/10 text-foreground shadow-sm backdrop-blur-md hover:bg-white/15",
        secondary: "ui-button-secondary border border-white/15 bg-white/10 text-foreground shadow-sm backdrop-blur-md hover:bg-white/15",
        ghost: "ui-button-ghost text-foreground hover:bg-white/10 hover:text-foreground",
        link: "rounded-md text-primary underline-offset-4 hover:underline",
      },
      size: {
        default: "h-9 px-4 py-2",
        sm: "h-8 px-3.5 text-xs",
        lg: "h-11 px-7 text-[15px]",
        icon: "h-9 w-9",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  },
);

const Button = React.forwardRef(
  ({ className, variant = "default", size = "default", asChild = false, type = "button", glass, children, ...props }, ref) => {
    const isCard =
      glass === "card" ||
      (typeof className === "string" && /\b(assets-card|workflow-output)\b/.test(className));
    const useGlass =
      !asChild &&
      glass !== false &&
      (glass === true || isCard || (variant !== "ghost" && variant !== "link"));

    if (asChild) {
      return (
        <Slot className={cn(buttonVariants({ variant, size, className }))} ref={ref} {...props}>
          {children}
        </Slot>
      );
    }

    if (!useGlass) {
      return (
        <button className={cn(buttonVariants({ variant, size, className }))} ref={ref} type={type} {...props}>
          {children}
        </button>
      );
    }

    const tinted = variant === "default" || variant === "destructive";
    const optics = isCard
      ? PANTHER_CARD_OPTICS
      : tinted
        ? PANTHER_ACCENT_OPTICS
        : PANTHER_BUTTON_OPTICS;

    return (
      <button
        data-glass-host=""
        className={cn(buttonVariants({ variant, size, className }), "overflow-visible")}
        ref={ref}
        type={type}
        {...props}
      >
        <GlassLayer
          material={tinted ? "tinted" : "clear"}
          tint={isCard ? 0.54 : tinted ? undefined : 0.44}
          blur={isCard ? 4 : tinted ? 0 : 6}
          swell={!isCard}
          pull={!isCard && size !== "icon"}
          optics={optics}
        />
        {children}
      </button>
    );
  },
);
Button.displayName = "Button";

export { Button, buttonVariants };
