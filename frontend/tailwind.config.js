/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  // 深色模式由 <html class="dark"> 控制（首屏在 index.html 内联脚本里先判一次，避免闪白）
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        /**
         * 品牌蓝：通过 CSS 变量取值，深色模式下 50~300 翻成深蓝底，400~900 保持饱和。
         * 于是 bg-brand-50 / text-accent 这类写法两套主题都成立，无需逐处写 dark:。
         */
        brand: {
          50: 'rgb(var(--brand-50) / <alpha-value>)',
          100: 'rgb(var(--brand-100) / <alpha-value>)',
          200: 'rgb(var(--brand-200) / <alpha-value>)',
          300: 'rgb(var(--brand-300) / <alpha-value>)',
          400: 'rgb(var(--brand-400) / <alpha-value>)',
          500: 'rgb(var(--brand-500) / <alpha-value>)',
          600: 'rgb(var(--brand-600) / <alpha-value>)',
          700: 'rgb(var(--brand-700) / <alpha-value>)',
          800: 'rgb(var(--brand-800) / <alpha-value>)',
          900: 'rgb(var(--brand-900) / <alpha-value>)',
          950: 'rgb(var(--brand-950) / <alpha-value>)',
          DEFAULT: 'rgb(var(--brand-600) / <alpha-value>)',
        },
        /** 品牌前景色：浅色下深蓝字，深色下浅蓝字 */
        accent: 'rgb(var(--accent) / <alpha-value>)',
        /** 信号琥珀：运行中 / 等待人工——「现在要看」的唯一颜色 */
        signal: {
          DEFAULT: 'rgb(var(--signal) / <alpha-value>)',
          ink: 'rgb(var(--signal-ink) / <alpha-value>)',
          soft: 'rgb(var(--signal-soft) / <alpha-value>)',
        },
        /** 墨色实心块（主按钮、选中胶囊）上的前景色 */
        'on-ink': 'rgb(var(--on-ink) / <alpha-value>)',

        /** 页面底色 */
        canvas: 'rgb(var(--canvas) / <alpha-value>)',
        /** 卡片 / 弹层 / 输入框表面 */
        surface: {
          DEFAULT: 'rgb(var(--surface) / <alpha-value>)',
          muted: 'rgb(var(--surface-muted) / <alpha-value>)',
          subtle: 'rgb(var(--surface-subtle) / <alpha-value>)',
          inset: 'rgb(var(--surface-inset) / <alpha-value>)',
          /** 品牌表面：激活态 / hero 的极淡蓝底 */
          brand: 'rgb(var(--surface-brand) / <alpha-value>)',
          'brand-strong': 'rgb(var(--surface-brand-strong) / <alpha-value>)',
        },
        /** 描边 / 分割线 */
        line: {
          DEFAULT: 'rgb(var(--line) / <alpha-value>)',
          strong: 'rgb(var(--line-strong) / <alpha-value>)',
          subtle: 'rgb(var(--line-subtle) / <alpha-value>)',
        },
        /** 文字层级：ink > soft > muted > faint */
        ink: {
          DEFAULT: 'rgb(var(--ink) / <alpha-value>)',
          soft: 'rgb(var(--ink-soft) / <alpha-value>)',
          muted: 'rgb(var(--ink-muted) / <alpha-value>)',
          faint: 'rgb(var(--ink-faint) / <alpha-value>)',
        },
      },
      fontFamily: {
        /**
         * 正文：拉丁字形用自托管的 Hanken Grotesk（可变字重），
         * 中文交给 PingFang / 微软雅黑——CJK 系统字形在各自平台上本就是最优解。
         */
        sans: [
          '"Hanken Grotesk"',
          '-apple-system',
          'BlinkMacSystemFont',
          '"PingFang SC"',
          '"Hiragino Sans GB"',
          '"Microsoft YaHei"',
          '"Noto Sans SC"',
          'sans-serif',
        ],
        /** 展示：Bricolage Grotesque，只给页面标题与指标大数字，克制使用 */
        display: [
          '"Bricolage Grotesque"',
          '"Hanken Grotesk"',
          '-apple-system',
          'BlinkMacSystemFont',
          '"PingFang SC"',
          '"Microsoft YaHei"',
          'sans-serif',
        ],
        mono: [
          '"JetBrains Mono"',
          '"SF Mono"',
          'SFMono-Regular',
          'Menlo',
          'Consolas',
          'Monaco',
          'monospace',
        ],
      },
      /**
       * 字阶（全站只允许这四档 + Tailwind 内置档）：
       * micro 12px 元信息 / ui 13px 界面文字 / body 14px 卡片正文与标题 /
       * page-title 20px 页面主标题。
       *
       * 此前页面里散落着 10/10.5/11/11.5/12.5/13/13.5px 七种随手写的字号，
       * 层级互相打架，是「显得脏」的主要原因之一。收敛之后，
       * 「这是标题 / 这是正文 / 这是元信息」不再需要靠颜色和加粗去猜。
       */
      fontSize: {
        micro: ['0.75rem', { lineHeight: '1.125rem' }],
        ui: ['0.8125rem', { lineHeight: '1.25rem' }],
        body: ['0.875rem', { lineHeight: '1.375rem' }],
        '2xs': ['0.6875rem', { lineHeight: '1rem' }],
        /** 页面主标题：主流工作台（Linear / Vercel）用 20px 而非 28px，
            标题抢戏会让内容区的信息密度显得更低 */
        'page-title': ['1.375rem', { lineHeight: '1.75rem', letterSpacing: '-0.02em' }],
        'page-title-sm': ['1.125rem', { lineHeight: '1.625rem', letterSpacing: '-0.01em' }],
      },
      /**
       * 阴影系统：三层分工（对齐 Stripe / Linear 的「环境光 + 接触影」做法）。
       * - card：卡片静态态。环境光（大扩散低透明度）+ 接触影（1px 贴边），
       *   比单层 1px 边框更柔和但仍有清晰的浮起感；
       * - lift：hover 态。扩散更大、透明度更高，配合 translateY(-1px) 有「抬起」感；
       * - pop：浮层（菜单/弹窗）。最深的一档；
       * - glow：品牌色光晕，只给主按钮与 hero 元素——纯灰阴影没有「品牌感」。
       */
      boxShadow: {
        /** 「调度台」：层级靠 1px 线与明度差，阴影只做极轻的接触影 */
        card: '0 1px 0 0 rgb(var(--shadow) / 0.04)',
        lift: '0 1px 2px 0 rgb(var(--shadow) / 0.06), 0 8px 20px -12px rgb(var(--shadow) / 0.18)',
        panel: '0 1px 2px 0 rgb(var(--shadow) / 0.05), 0 12px 32px -16px rgb(var(--shadow) / 0.22)',
        pop: '0 0 0 1px rgb(var(--shadow) / 0.04), 0 20px 48px -20px rgb(var(--shadow) / 0.32)',
        /** 历史名：原品牌光晕，现退化为接触影（不再有彩色投影） */
        glow: '0 1px 0 0 rgb(var(--shadow) / 0.08)',
        'btn-primary': '0 1px 0 0 rgb(var(--shadow) / 0.08)',
        field: 'none',
        'nav-active': 'none',
      },
      borderRadius: {
        lg: '0.4375rem',
        xl: '0.625rem',
        '2xl': '0.875rem',
        '3xl': '1.125rem',
      },
      /**
       * 全局层级（唯一真实来源）：
       * header 吸顶导航 / dropdown 浮层菜单 / palette 命令面板 /
       * skip 跳转链接（聚焦时）/ modal 模态 / toast 轻提示。
       * 此前 Modal z-[80]、Toast z-[90]、面板 z-[60] 散落四处，
       * 任何新浮层都要先考古一遍数字；收敛后按语义取用。
       *
       * sticky（30）：页面内的吸顶工具条（看板筛选条）。
       * 必须**低于** header（40）——Topbar 是 z-40 的层叠上下文，头像下拉
       * 面板虽在内部用 z-50，整体仍被压在 header 的 40 里；工具条若也用
       * 40，凭 DOM 顺序就能盖住整个 Topbar（含展开的下拉菜单）。
       */
      zIndex: {
        sticky: '30',
        header: '40',
        dropdown: '50',
        palette: '60',
        skip: '60',
        modal: '80',
        toast: '90',
      },
      /**
       * focus-visible 的 ring offset 色缺省是纯白，深色主题下焦点环外
       * 会挂一圈白边（与「切主题不写 dark:」的令牌承诺相悖）。
       * 这里把默认 offset 收口到 surface，Button 之外各处的
       * ring-offset-2 不再需要逐个补 ring-offset-surface。
       */
      ringOffsetColor: {
        DEFAULT: 'rgb(var(--surface) / <alpha-value>)',
      },
      spacing: {
        /** 侧栏宽度（展开 / 收起），布局与内容偏移共用一份真实来源 */
        rail: '4.75rem',
        sidebar: '16rem',
      },
      transitionTimingFunction: {
        'out-expo': 'cubic-bezier(0.16, 1, 0.3, 1)',
      },
      keyframes: {
        'fade-in': {
          from: { opacity: '0' },
          to: { opacity: '1' },
        },
        'fade-in-up': {
          from: { opacity: '0', transform: 'translateY(8px)' },
          to: { opacity: '1', transform: 'translateY(0)' },
        },
        'pop-in': {
          from: { opacity: '0', transform: 'translateY(10px) scale(0.975)' },
          to: { opacity: '1', transform: 'translateY(0) scale(1)' },
        },
        'slide-in-right': {
          from: { opacity: '0', transform: 'translateX(16px)' },
          to: { opacity: '1', transform: 'translateX(0)' },
        },
        'slide-in-left': {
          from: { opacity: '0', transform: 'translateX(-16px)' },
          to: { opacity: '1', transform: 'translateX(0)' },
        },
        shimmer: {
          '100%': { transform: 'translateX(100%)' },
        },
        'pulse-ring': {
          '0%': { boxShadow: '0 0 0 0 rgb(var(--signal) / 0.45)' },
          '70%': { boxShadow: '0 0 0 6px rgb(var(--signal) / 0)' },
          '100%': { boxShadow: '0 0 0 0 rgb(var(--signal) / 0)' },
        },
        indeterminate: {
          '0%': { transform: 'translateX(-100%)' },
          '100%': { transform: 'translateX(320%)' },
        },
      },
      animation: {
        'fade-in': 'fade-in 0.18s ease-out both',
        'fade-in-up': 'fade-in-up 0.24s cubic-bezier(0.16, 1, 0.3, 1) both',
        'pop-in': 'pop-in 0.22s cubic-bezier(0.16, 1, 0.3, 1) both',
        'slide-in-right': 'slide-in-right 0.22s cubic-bezier(0.16, 1, 0.3, 1) both',
        'slide-in-left': 'slide-in-left 0.22s cubic-bezier(0.16, 1, 0.3, 1) both',
        shimmer: 'shimmer 1.6s infinite',
        'pulse-ring': 'pulse-ring 2s infinite',
        indeterminate: 'indeterminate 1.2s ease-in-out infinite',
      },
    },
  },
  plugins: [],
}
