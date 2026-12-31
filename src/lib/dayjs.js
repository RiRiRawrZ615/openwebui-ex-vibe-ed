import dayjs from 'dayjs';

// Locales were 108 static imports, which put a 131KB chunk full of translations into the
// first paint for everyone regardless of language (measured Dec 31 2026: dayjs was 108 of
// 117 modules in that chunk). They are loaded on demand now, one tiny chunk the first
// time a language is actually selected. English is built into dayjs, so nothing needs to
// be fetched for the default case.

// Each locale file registers itself with dayjs on import, so the only job here is picking
// the right one to fetch and then telling dayjs to use it.
const localeLoaders = import.meta.glob('/node_modules/dayjs/locale/*.js');

/** Every locale file that exists, as a Set of the bare codes the files are named after. */
const AVAILABLE = new Set(
	Object.keys(localeLoaders).map((path) => path.split('/').pop()?.replace(/\.js$/, '') ?? '')
);

const loaded = new Set(['en']);

/** @param {string | undefined | null} language */
const candidatesFor = (language) => {
	const code = (language ?? 'en').toLowerCase();
	const parts = code.split('-');
	const list = [code];
	if (parts.length > 1) list.push(parts.join('-'));
	list.push(parts[0]);
	// dayjs bundles en; the other English variants are optional
	list.push('en');
	return list;
};

/**
 * Resolve the dayjs locale code for a language tag, or 'en' when none is known.
 * Synchronous and safe before any locale chunk has been fetched: an unloaded locale reads
 * as 'en' until loadDayjsLocale() finishes, and callers get re-rendered then.
 */
/** @param {string | undefined | null} language */
export const getDayjsLocale = (language) => {
	const code = (language ?? 'en').toLowerCase();
	const lower = code.toLowerCase();
	return (
		[code, lower, lower.split('-')[0], 'en'].find(
			(candidate) => candidate === 'en' || dayjs.Ls[candidate] || loaded.has(candidate)
		) ?? 'en'
	);
};

/** Resolve to a locale file that actually exists for this language tag, or null. */
/** @param {string | undefined | null} language */
const fileFor = (language) => {
	for (const candidate of candidatesFor(language)) {
		if (candidate === 'en') continue;
		if (AVAILABLE.has(candidate) && localeLoaders[`/node_modules/dayjs/locale/${candidate}.js`]) {
			return candidate;
		}
	}
	return null;
};

/**
 * Fetch and register the dayjs locale for a language tag, then select it.
 * Resolves to the chosen code, or null when there is no locale file for the tag.
 * Idempotent: a locale that is already loaded resolves immediately.
 */
/** @param {string | undefined | null} language */
export const loadDayjsLocale = async (language) => {
	const file = fileFor(language);
	if (!file) {
		dayjs.locale('en');
		return null;
	}
	if (!loaded.has(file)) {
		try {
			await localeLoaders[`/node_modules/dayjs/locale/${file}.js`]();
			loaded.add(file);
		} catch {
			return null;
		}
	}
	if (dayjs.Ls[file]) {
		dayjs.locale(file);
		return file;
	}
	return null;
};

export default dayjs;
