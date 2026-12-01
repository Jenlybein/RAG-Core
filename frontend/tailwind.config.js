/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{vue,ts}'],
  future: {
    // 触屏设备上自动把 hover: 包装在 @media (hover: hover) 中，杜绝点击黏滞悬停
    hoverOnlyWhenSupported: true,
  },
  theme: {
    extend: {
      colors: {
        canvas: 'rgb(var(--c-canvas) / <alpha-value>)',
        surface: 'rgb(var(--c-surface) / <alpha-value>)',
        'surface-muted': 'rgb(var(--c-surface-muted) / <alpha-value>)',
        'surface-sunken': 'rgb(var(--c-surface-sunken) / <alpha-value>)',

        ink: 'rgb(var(--c-ink) / <alpha-value>)',
        muted: 'rgb(var(--c-muted) / <alpha-value>)',
        faint: 'rgb(var(--c-faint) / <alpha-value>)',
        disabled: 'rgb(var(--c-disabled) / <alpha-value>)',

        line: 'rgb(var(--c-line) / <alpha-value>)',
        'line-strong': 'rgb(var(--c-line-strong) / <alpha-value>)',

        accent: {
          DEFAULT: 'rgb(var(--c-accent) / <alpha-value>)',
          hover: 'rgb(var(--c-accent-hover) / <alpha-value>)',
          soft: 'rgb(var(--c-accent-soft) / <alpha-value>)',
        },
        brand: 'rgb(var(--c-brand) / <alpha-value>)',
        danger: 'rgb(var(--c-danger) / <alpha-value>)',
        star: 'rgb(var(--c-star) / <alpha-value>)',

        // 语义状态色（Light & Dark 成对，彻底取代裸 amber-50 / red-50 / #fff8e6）
        ok: {
          DEFAULT: 'rgb(var(--c-ok) / <alpha-value>)',
          bg: 'rgb(var(--c-ok-bg) / <alpha-value>)',
          border: 'rgb(var(--c-ok-border) / <alpha-value>)',
        },
        fail: {
          DEFAULT: 'rgb(var(--c-fail) / <alpha-value>)',
          bg: 'rgb(var(--c-fail-bg) / <alpha-value>)',
          border: 'rgb(var(--c-fail-border) / <alpha-value>)',
        },
        indexing: {
          DEFAULT: 'rgb(var(--c-indexing) / <alpha-value>)',
          bg: 'rgb(var(--c-indexing-bg) / <alpha-value>)',
          border: 'rgb(var(--c-indexing-border) / <alpha-value>)',
        },
        queued: {
          DEFAULT: 'rgb(var(--c-queued) / <alpha-value>)',
          bg: 'rgb(var(--c-queued-bg) / <alpha-value>)',
          border: 'rgb(var(--c-queued-border) / <alpha-value>)',
        },
        unknown: {
          DEFAULT: 'rgb(var(--c-unknown) / <alpha-value>)',
          bg: 'rgb(var(--c-unknown-bg) / <alpha-value>)',
          border: 'rgb(var(--c-unknown-border) / <alpha-value>)',
        },

        slate: {
          50: 'rgb(var(--c-slate-50) / <alpha-value>)',
          100: 'rgb(var(--c-slate-100) / <alpha-value>)',
          200: 'rgb(var(--c-slate-200) / <alpha-value>)',
          300: 'rgb(var(--c-slate-300) / <alpha-value>)',
          400: 'rgb(var(--c-slate-400) / <alpha-value>)',
          500: 'rgb(var(--c-slate-500) / <alpha-value>)',
          600: 'rgb(var(--c-slate-600) / <alpha-value>)',
          700: 'rgb(var(--c-slate-700) / <alpha-value>)',
          800: 'rgb(var(--c-slate-800) / <alpha-value>)',
          900: 'rgb(var(--c-slate-900) / <alpha-value>)',
        },
      },
      fontFamily: {
        sans: [
          '-apple-system',
          'BlinkMacSystemFont',
          '"SF Pro Text"',
          '"Inter"',
          '"Helvetica Neue"',
          '"Segoe UI"',
          '"PingFang SC"',
          '"Hiragino Sans GB"',
          '"Microsoft YaHei"',
          'sans-serif',
        ],
        mono: ['"JetBrains Mono"', '"SF Mono"', 'Menlo', 'Consolas', 'monospace'],
      },
      borderRadius: {
        card: '16px',
        control: '10px',
        small: '8px',
        pill: '999px',
      },
      boxShadow: {
        card: '0 1px 2px rgb(15 23 42 / 0.04), 0 6px 18px -10px rgb(15 23 42 / 0.12)',
        lift: '0 4px 12px rgb(15 23 42 / 0.08), 0 24px 48px -20px rgb(15 23 42 / 0.24)',
        nav: '0 1px 2px rgb(15 23 42 / 0.05), 0 6px 16px -12px rgb(15 23 42 / 0.14)',
        sheen: 'inset 0 1px 0 rgb(255 255 255 / 0.85)',
      },
      letterSpacing: {
        tightest: '-0.025em',
      },
      maxWidth: {
        page: '1360px',
      },
      transitionTimingFunction: {
        'ease-out-expo': 'cubic-bezier(0.23, 1, 0.32, 1)',
        'ease-in-out-quint': 'cubic-bezier(0.77, 0, 0.175, 1)',
        drawer: 'cubic-bezier(0.32, 0.72, 0, 1)',
      },
    },
  },
  plugins: [],
}
