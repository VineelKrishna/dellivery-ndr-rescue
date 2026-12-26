declare namespace JSX {
  interface IntrinsicAttributes { key?: string | number; }
  interface IntrinsicElements {
    [element: string]: any;
  }
}

declare module 'react' {
  export type FormEvent = any;
  export function useState<T>(initial: T): [T, (value: T | ((previous: T) => T)) => void];
  export function useEffect(effect: () => void | (() => void), dependencies?: unknown[]): void;
  export const useLayoutEffect: typeof useEffect;
  export function useRef<T>(initial: T): { current: T };
  export function useRef<T>(initial: T | null): { current: T | null };
  export function useMemo<T>(factory: () => T, dependencies: unknown[]): T;
  const React: any;
  export default React;
}

declare module 'react-dom/client' {
  export function createRoot(element: Element): { render(node: any): void };
}

declare module 'react/jsx-runtime' {
  export const jsx: any;
  export const jsxs: any;
  export const Fragment: any;
}

declare module '*.css';
