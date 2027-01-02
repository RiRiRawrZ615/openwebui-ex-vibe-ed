<script lang="ts">
	import { getContext, createEventDispatcher } from 'svelte';
	const i18n = getContext('i18n');
	const dispatch = createEventDispatcher();

	import { toast } from 'svelte-sonner';
	import { createNewFolder, deleteFolderById, updateFolderParentIdById } from '$lib/apis/folders';
	import { getChatsByFolderId, updateChatFolderIdById } from '$lib/apis/chats';
	import RecursiveFolder from './RecursiveFolder.svelte';
	import FolderMoveMenu from './FolderMoveMenu.svelte';
	import FolderIcon from './icons/Folder.svelte';
	import CopyIcon from './icons/Copy.svelte';
	import TrashIcon from './icons/Trash.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';

	export let folderRegistry = {};

	export let folders = {};
	export let shiftKey = false;

	export let onDelete = () => {};
	export let onFolderUnreadCounts = () => {};

	// Multi-select (1.3.1). selectMode is driven by the toggle beside the Folders header;
	// selectedIds is the live selection. The bulk bar acts on the selection with the same
	// folder/chats APIs the single-folder menu uses, then asks the sidebar to refetch the
	// tree so deletes, moves and copies are reflected immediately.
	export let selectMode = false;
	let selectedIds: string[] = [];
	let busy = false;
	let showMoveMenu = false;

	const toggleSelect = (id: string) => {
		selectedIds = selectedIds.includes(id)
			? selectedIds.filter((x) => x !== id)
			: [...selectedIds, id];
	};

	const clearSelection = () => {
		selectedIds = [];
		showMoveMenu = false;
	};

	// Ask the sidebar to refetch the folder tree and refresh the chat lists after a bulk
	// structural change. The folder object is only rebuilt by the sidebar's initFolders, so
	// a delete/move/copy must trigger it or the tree keeps showing the old structure.
	const refreshTree = () => {
		dispatch('refreshFolders');
		dispatch('update');
	};

	// A folder is a descendant of `ancestorId` if walking parent_id upward reaches it.
	const isDescendantOf = (folderId: string, ancestorId: string): boolean => {
		let cur = folders[folderId]?.parent_id ?? null;
		const seen = new Set<string>();
		while (cur && !seen.has(cur)) {
			if (cur === ancestorId) return true;
			seen.add(cur);
			cur = folders[cur]?.parent_id ?? null;
		}
		return false;
	};

	// Valid move targets: not selected, and not a descendant of a selected folder
	// (moving a folder into its own descendant would orphan the subtree).
	$: moveTargets = Object.keys(folders)
		.filter((id) => folders[id]?.name)
		.filter((id) => !selectedIds.includes(id))
		.filter((id) => !selectedIds.some((sel) => isDescendantOf(id, sel)));

	const bulkDelete = async () => {
		if (busy || selectedIds.length === 0) return;
		busy = true;
		let ok = 0;
		for (const id of selectedIds) {
			const res = await deleteFolderById(localStorage.token, id, true).catch(() => null);
			if (res) ok++;
		}
		busy = false;
		toast.success(`${ok} folder${ok === 1 ? '' : 's'} deleted`);
		clearSelection();
		refreshTree();
	};

	const bulkMove = async (targetId: string) => {
		if (busy || selectedIds.length === 0 || !targetId) return;
		busy = true;
		let ok = 0;
		for (const id of selectedIds) {
			const res = await updateFolderParentIdById(localStorage.token, id, targetId).catch(() => null);
			if (res) ok++;
		}
		busy = false;
		toast.success(`${ok} folder${ok === 1 ? '' : 's'} moved`);
		clearSelection();
		refreshTree();
	};

	const bulkCopy = async () => {
		if (busy || selectedIds.length === 0) return;
		busy = true;
		let ok = 0;
		for (const id of selectedIds) {
			const src = folders[id];
			if (!src) continue;
			// Duplicate the folder, then relocate its chats into the copy.
			const newFolder = await createNewFolder(localStorage.token, {
				name: `${src.name} copy`,
				parent_id: src.parent_id ?? null,
				meta: src.meta ?? {},
				data: src.data ?? {}
			}).catch(() => null);
			if (!newFolder) continue;
			const chats = await getChatsByFolderId(localStorage.token, id).catch(() => []);
			for (const chat of chats ?? []) {
				await updateChatFolderIdById(localStorage.token, chat.id, newFolder.id).catch(() => null);
			}
			ok++;
		}
		busy = false;
		toast.success(`${ok} folder${ok === 1 ? '' : 's'} copied`);
		clearSelection();
		refreshTree();
	};

	let ownedList = [];
	let sharedList = [];

	$: {
		const rootKeys = Object.keys(folders)
			.filter((key) => {
				const f = folders[key];
				if (!f.name) return false;
				// Root folder: no parent, or shared folder whose parent isn't in our folders
				if (f.shared) {
					return !f.parent_id || !folders[f.parent_id];
				}
				return f.parent_id === null;
			})
			.sort((a, b) =>
				(folders[a].name ?? '').localeCompare(folders[b].name ?? '', undefined, {
					numeric: true,
					sensitivity: 'base'
				})
			);
		ownedList = rootKeys.filter((key) => !folders[key].shared);
		sharedList = rootKeys.filter((key) => folders[key].shared);
	}

	const onItemMove = (e) => {
		if (e.originFolderId) {
			folderRegistry[e.originFolderId]?.setFolderItems();
		}
	};
</script>

{#if selectMode && selectedIds.length > 0}
	<div class="flex items-center gap-0.5 px-1.5 py-1 text-[0.6875rem] text-gray-400 dark:text-gray-500">
		<span>{selectedIds.length} selected</span>
		<div class="flex-1"></div>
		<!-- The SAME move menu the chat selection bar uses (FolderMoveMenu), so both
		     selection surfaces share one menu, one look, one behaviour. -->
		<FolderMoveMenu
			targets={moveTargets.map((targetId) => ({ id: targetId, name: folders[targetId].name }))}
			disabled={busy}
			label={$i18n.t('Move')}
			on:select={(e) => bulkMove(e.detail)}
		/>
		<Tooltip content={$i18n.t('Copy')}>
			<button
				type="button"
				class="p-1 rounded-lg hover:text-gray-600 dark:hover:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-900 disabled:opacity-40"
				disabled={busy}
				on:click={bulkCopy}
			>
				<CopyIcon className="size-3.5" />
			</button>
		</Tooltip>
		<Tooltip content={$i18n.t('Delete')}>
			<button
				type="button"
				class="p-1 rounded-lg hover:text-red-500 hover:bg-gray-100 dark:hover:bg-gray-900 disabled:opacity-40"
				disabled={busy}
				on:click={bulkDelete}
			>
				<TrashIcon className="size-3.5" />
			</button>
		</Tooltip>
	</div>
{/if}

{#if ownedList.length > 0}
	<div role="list">
		{#each ownedList as folderId (folderId)}
			<RecursiveFolder
				className=""
				bind:folderRegistry
				{folders}
				{folderId}
				{shiftKey}
				{onDelete}
				{onItemMove}
				{onFolderUnreadCounts}
				{selectMode}
				{selectedIds}
				onToggleSelect={toggleSelect}
				on:import={(e) => {
					dispatch('import', e.detail);
				}}
				on:update={(e) => {
					dispatch('update', e.detail);
				}}
				on:change={(e) => {
					dispatch('change', e.detail);
				}}
			/>
		{/each}
	</div>
{/if}

{#if sharedList.length > 0}
	<div class="w-full pl-2.5 text-[0.6875rem] text-gray-400 dark:text-gray-600 pt-2 pb-0.5">
		{$i18n.t('Shared')}
	</div>
	<div role="list">
		{#each sharedList as folderId (folderId)}
			<RecursiveFolder
				className=""
				bind:folderRegistry
				{folders}
				{folderId}
				{shiftKey}
				{onDelete}
				{onItemMove}
				{onFolderUnreadCounts}
				{selectMode}
				{selectedIds}
				onToggleSelect={toggleSelect}
				on:import={(e) => {
					dispatch('import', e.detail);
				}}
				on:update={(e) => {
					dispatch('update', e.detail);
				}}
				on:change={(e) => {
					dispatch('change', e.detail);
				}}
			/>
		{/each}
	</div>
{/if}