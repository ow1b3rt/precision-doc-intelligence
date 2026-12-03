"use client";

import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { clsx } from "clsx";
import { twMerge } from "tailwind-merge";
import type { ButtonHTMLAttributes } from "react";

const buttonVariants = cva("btn", { variants: { variant: { primary: "primary", secondary: "secondary", ghost: "ghost" } }, defaultVariants: { variant: "secondary" } });

// shadcn/ui Button adapted to the workspace variants.
export function Button({ variant, className, asChild, ...props }: ButtonHTMLAttributes<HTMLButtonElement>
  & VariantProps<typeof buttonVariants> & { asChild?: boolean }) {
  const Component = asChild ? Slot : "button";
  return <Component data-slot="button" className={twMerge(clsx(buttonVariants({ variant }), className))} {...props} />;
}
