import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";

const eslintConfig = defineConfig([
  ...nextVitals,
  ...nextTs,
  {
    // Dates are written through src/lib/dates.ts, so every screen reads the
    // same ("Dec 14, 2026, 3:00 PM"), not the browser's numeric default.
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/lib/dates.ts"],
    rules: {
      "no-restricted-syntax": ["error",
        { selector: "CallExpression[callee.property.name=/^toLocale(Date|Time)String$/][arguments.length=0]", message: "Write dates with formatWhen or formatDay from @/lib/dates." },
        { selector: "CallExpression[callee.property.name='toLocaleString'][arguments.length=0][callee.object.type='NewExpression'][callee.object.callee.name='Date']", message: "Write dates with formatWhen or formatDay from @/lib/dates." },
        { selector: "CallExpression[callee.property.name='pop'][callee.object.type='CallExpression'][callee.object.callee.property.name='split'][callee.object.arguments.0.value='/']", message: "Name a model with modelName or producedByName from @/lib/produced-by." },
        // A solid button is the view's one primary action, drawn by workspace-primary;
        // others use workspace-control, and views use workspace-tab (globals.css).
        { selector: "JSXOpeningElement[name.name=/^(button|Link|a)$/] > JSXAttribute[name.name='className'] Literal[value=/(^|\\s)(bg-(sky|blue)-[5-9]00|bg-foreground|bg-slate-900|bg-action)(\\s|$)/]", message: "Use workspace-primary for the one primary action, workspace-control or workspace-tab otherwise." },
        // A bordered, padded button or link is a workspace-control. Cards (text-left) and
        // buttons coloured for a meaning (other border colours) are left alone.
        { selector: "JSXOpeningElement[name.name=/^(button|Link|a)$/] > JSXAttribute[name.name='className'] Literal[value=/(^|\\s)border(\\s|$)/][value=/(^|\\s)border-line/][value=/(^|\\s)px-/][value!=/text-left/]", message: "Use workspace-control for a bordered button or link." },
        { selector: "JSXOpeningElement[name.name=/^(button|Link|a)$/] > JSXAttribute[name.name='className'] TemplateElement[value.raw=/(^|\\s)(bg-(sky|blue)-[5-9]00|bg-foreground|bg-slate-900|bg-action)(\\s|$)/]", message: "Use workspace-primary for the one primary action, workspace-control or workspace-tab otherwise." },
      ],
    },
  },
  // Override default ignores of eslint-config-next.
  globalIgnores([
    // Default ignores of eslint-config-next:
    ".next/**",
    ".next-dev/**",
    ".next-verification/**",
    "out/**",
    "build/**",
    "next-env.d.ts",
  ]),
]);

export default eslintConfig;
