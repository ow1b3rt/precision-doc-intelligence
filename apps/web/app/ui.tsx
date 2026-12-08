"use client";

import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { clsx } from "clsx";
import { FileStack } from "lucide-react";
import { twMerge } from "tailwind-merge";
import type { ButtonHTMLAttributes, ReactNode } from "react";

export const applicationName = "Precision Document Intelligence";

export function Brand() {
  return <span className="brand"><FileStack size={20} className="brand-icon" aria-hidden="true" />
    <span>{applicationName}</span></span>;
}

export function PageHeader({ title, description, children }: { title: string; description?: string; children?: ReactNode }) {
  return <header className="page-heading">
    <div><h1>{title}</h1>{description && <p className="muted">{description}</p>}</div>
    {children && <div className="row page-actions">{children}</div>}
  </header>;
}

export function StatusBadge({ value, children }: { value: string; children: ReactNode }) {
  return <span className="pill" data-status={value.toLowerCase()}>{children}</span>;
}

const buttonVariants = cva("btn", { variants: { variant: { primary: "primary", secondary: "secondary", ghost: "ghost" } }, defaultVariants: { variant: "secondary" } });

// shadcn/ui Button adapted to the workspace variants.
export function Button({ variant, className, asChild, ...props }: ButtonHTMLAttributes<HTMLButtonElement>
  & VariantProps<typeof buttonVariants> & { asChild?: boolean }) {
  const Component = asChild ? Slot : "button";
  return <Component data-slot="button" className={twMerge(clsx(buttonVariants({ variant }), className))} {...props} />;
}
