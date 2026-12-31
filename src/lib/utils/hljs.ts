/**
 * Lazy highlight.js language loader.
 *
 * The full highlight.js entry registers 192 languages and was measured at 55.7% of the
 * 1.4MB first-paint chunk (build._app.immutable.chunks, Dec 31 2026). The `common` build
 * covers the 28 languages that actually show up in chat (python, bash, json, ts, rust,
 * c, cpp, sql, yaml, ...) at a fraction of the size. Everything else is registered on
 * demand, one tiny chunk per language, only when a fence asks for it.
 *
 * getLanguage() keeps the same shape callers already expect, so CodeBlock can ask
 * `await ensureLanguage(lang)` before highlighting and the sync path never changes.
 */
import hljs from 'highlight.js/lib/common';

// Every language file becomes its own lazy chunk. Vite splits these; nothing here is
// in the initial bundle because the glob is only dereferenced inside the async loader.
const loaders = import.meta.glob('/node_modules/highlight.js/es/languages/*.js', {
	import: 'default'
});

const pending = new Map<string, Promise<boolean>>();

/** Aliases hljs accepts that do not match the file name. */
const ALIAS: Record<string, string> = {
	dockerfile: 'dockerfile',
	docker: 'dockerfile',
	ps1: 'powershell',
	pwsh: 'powershell',
	tex: 'latex',
	latex: 'latex',
	md: 'markdown',
	yml: 'yaml',
	sh: 'bash',
	zsh: 'bash',
	ts: 'typescript',
	js: 'javascript',
	py: 'python',
	'c++': 'cpp',
	'c#': 'csharp',
	cs: 'csharp',
	html: 'xml',
	vue: 'xml',
	svelte: 'xml',
	text: 'plaintext',
	txt: 'plaintext'
};

const resolveName = (lang: string): string => {
	const lower = (lang ?? '').trim().toLowerCase();
	return ALIAS[lower] ?? lower;
};

const loaderFor = (name: string) => {
	// A language file is named after the language; hljs registers its own aliases from
	// inside the file, so one lookup by file name is enough.
	return loaders[`/node_modules/highlight.js/es/languages/${name}.js`];
};

/**
 * Make sure `lang` is registered, loading its definition lazily if the common build does
 * not already carry it. Resolves false when there is no such language or the load failed,
 * which callers treat exactly like the old `hljs.getLanguage(lang)` false branch.
 */
export async function ensureLanguage(lang: string): Promise<boolean> {
	if (!lang) return false;
	if (hljs.getLanguage(lang)) return true;

	const name = resolveName(lang);
	if (hljs.getLanguage(name)) return true;

	const existing = pending.get(name);
	if (existing) return existing;

	const loader = loaderFor(name);
	if (!loader) return false;

	const job = loader()
		.then((mod: any) => {
			const def = mod?.default ?? mod;
			if (!def) return false;
			hljs.registerLanguage(name, def);
			// Some files register under their own canonical name, not the file name.
			return Boolean(hljs.getLanguage(name) || hljs.getLanguage(lang));
		})
		.catch(() => false)
		.finally(() => {
			pending.delete(name);
		});

	pending.set(name, job);
	return job;
}

export default hljs;
