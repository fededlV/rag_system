# Web Quality & Accessibility Checklist

- Enforce WCAG 2.1 AA contrast, keyboard navigation, semantic landmarks, and focus management.
- Set strict Content-Security-Policy (CSP), `X-Content-Type-Options: nosniff`, and `Referrer-Policy` headers.
- Track Core Web Vitals budgets (LCP < 2.5s, CLS < 0.1, INP < 200ms) and verify critical flows in Playwright E2E.
