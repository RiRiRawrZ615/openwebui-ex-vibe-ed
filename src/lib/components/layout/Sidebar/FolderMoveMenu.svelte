<script lang="ts">
	// The single "move to folder" menu used by BOTH selection surfaces: the folder bulk bar
	// (Folders.svelte) and the chat selection bar (Sidebar.svelte). One component, one look,
	// one behaviour, so the two bars cannot drift apart again. It renders a folder icon button
	// that opens a dropdown of candidate target folders; clicking one calls onSelect(folderId).
	//
	// side="top" so the menu opens UPWARD when the bar sits at the bottom of the sidebar,
	// instead of flowing down off-screen.

	import { createEventDispatcher } from 'svelte';
	import FolderIcon from './icons/Folder.svelte';
	import Tooltip from '$lib/components/common/Tooltip.svelte';
	import Dropdown from '$lib/components/common/Dropdown.svelte';
	import DropdownMenu from '$lib/components/common/DropdownMenu.svelte';

	export let targets: { id: string; name: string }[] = [];
	export let disabled = false;
	export let label = 'Move';

	const dispatch = createEventDispatcher();
	const onSelect = (id: string) => dispatch('select', id);
</script>

<Dropdown align="end" side="top" closeOnSelect>
	<button
		type="button"
		aria-label={label}
		disabled={disabled || targets.length === 0}
		class="flex size-6 items-center justify-center rounded-md hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-900 dark:hover:text-gray-100 disabled:opacity-40"
	>
		<Tooltip content={label}>
			<FolderIcon className="size-3.5" strokeWidth="1.7" />
		</Tooltip>
	</button>
	<div slot="content">
		<DropdownMenu className="min-w-[10.625rem] max-h-64 overflow-y-auto">
			{#each targets as target (target.id)}
				<button
					role="menuitem"
					type="button"
					class="flex h-[1.6875rem] w-full items-center gap-2 rounded-xl px-2 text-[0.8125rem] cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-900 overflow-hidden"
					on:click={() => onSelect(target.id)}
				>
					<FolderIcon className="size-3.5 shrink-0" />
					<div class="truncate">{target.name}</div>
				</button>
			{/each}
		</DropdownMenu>
	</div>
</Dropdown>