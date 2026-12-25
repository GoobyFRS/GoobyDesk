/**
 * GoobyDesk technician console: searching, filtering, sorting and bulk
 * actions for record tables, plus the change preview panel.
 */

const NARROW_SCREEN = "(max-width: 800px)";

/** Return the value a cell sorts by, preferring its data-sort-value. */
function cellSortValue(row, columnIndex) {
    const cell = row.cells[columnIndex];
    return cell.dataset.sortValue ?? cell.textContent.trim();
}

/** Sort the table by the clicked column, reversing it on a second click. */
function sortByColumn(sortButton) {
    const header = sortButton.closest("th");
    const body = header.closest("table").tBodies[0];
    const direction = header.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
    const factor = direction === "ascending" ? 1 : -1;

    const sortedRows = Array.from(body.rows).sort((firstRow, secondRow) => {
        const firstValue = cellSortValue(firstRow, header.cellIndex);
        const secondValue = cellSortValue(secondRow, header.cellIndex);
        return factor * firstValue.localeCompare(secondValue, undefined, { numeric: true });
    });

    header.parentElement.querySelectorAll("[aria-sort]").forEach((other) => other.removeAttribute("aria-sort"));
    header.setAttribute("aria-sort", direction);
    body.append(...sortedRows);
}

/** Return the checkboxes for selected tickets. */
function selectedCheckboxes(list) {
    return Array.from(list.querySelectorAll('input[name="ticket_numbers"]:checked'));
}

/** Swap the filter bar for bulk actions while any ticket is selected. */
function updateSelectionBar(list) {
    const selectionBar = list.querySelector("[data-selection-bar]");
    if (!selectionBar) {
        return;
    }
    const selectedCount = selectedCheckboxes(list).length;
    const visibleCount = list.querySelectorAll("[data-row]:not([hidden])").length;
    const selectAll = list.querySelector("[data-select-all]");

    selectionBar.hidden = selectedCount === 0;
    list.querySelector("[data-filter-bar]").hidden = selectedCount > 0;
    list.querySelector("[data-selected-count]").textContent = selectedCount;
    selectAll.checked = selectedCount > 0 && selectedCount === visibleCount;
    selectAll.indeterminate = selectedCount > 0 && selectedCount < visibleCount;
}

/** Show only rows matching the search box and every filter. */
function applyFilters(list) {
    const searchText = document.querySelector("[data-search]").value.trim().toLowerCase();
    const filters = Array.from(list.querySelectorAll("[data-filter]")).filter((select) => select.value);
    let visibleCount = 0;

    list.querySelectorAll("[data-row]").forEach((row) => {
        const matchesFilters = filters.every((select) => row.dataset[select.dataset.filter] === select.value);
        const isVisible = matchesFilters && row.textContent.toLowerCase().includes(searchText);
        row.hidden = !isVisible;
        visibleCount += isVisible ? 1 : 0;

        // Never leave a hidden ticket selected, or a bulk action would change it unseen.
        const checkbox = row.querySelector('input[name="ticket_numbers"]');
        if (checkbox && !isVisible) {
            checkbox.checked = false;
        }
    });

    list.querySelector("[data-visible-count]").textContent = visibleCount;
    list.querySelector("[data-empty]").hidden = visibleCount > 0;
    updateSelectionBar(list);
}

/** Show a problem inside the list. */
function showListMessage(list, text) {
    const message = list.querySelector("[data-message]");
    message.textContent = text;
    message.hidden = false;
}

/** Post one ticket action and return whether it succeeded. */
async function postTicketAction(ticketNumber, actionPath) {
    try {
        const response = await fetch(`/itsm/ticket/${encodeURIComponent(ticketNumber)}/${actionPath}`, {
            method: "POST",
            headers: { "Accept": "application/json" }
        });
        // An expired session redirects to the login page, which answers 200.
        return response.ok && !response.redirected;
    } catch (error) {
        console.error("Ticket action failed:", error);
        return false;
    }
}

/** Run an action on every selected ticket, one at a time. */
async function runBulkAction(list, actionButton) {
    const buttons = list.querySelectorAll("[data-selection-bar] button");
    const failedTickets = [];
    buttons.forEach((button) => { button.disabled = true; });

    for (const checkbox of selectedCheckboxes(list)) {
        const succeeded = await postTicketAction(checkbox.value, actionButton.dataset.bulkPath);
        if (succeeded) {
            checkbox.checked = false;
        } else {
            failedTickets.push(checkbox.value);
        }
    }

    if (!failedTickets.length) {
        location.reload();
        return;
    }
    buttons.forEach((button) => { button.disabled = false; });
    updateSelectionBar(list);
    showListMessage(list, `Could not update ${failedTickets.join(", ")}. Reload the page and try again.`);
}

/** Load a change into the preview without losing the current sort and filters. */
async function showChangePreview(link) {
    try {
        const response = await fetch(link.href);
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        const preview = page.getElementById("change-preview");
        if (!response.ok || !preview) {
            throw new Error("Preview missing from response.");
        }
        document.getElementById("change-preview").replaceWith(preview);
        document.querySelectorAll("[data-preview-link]").forEach((other) => other.removeAttribute("aria-current"));
        link.setAttribute("aria-current", "true");
        history.replaceState(null, "", link.href);
        // On narrower screens the preview sits below the table, possibly off screen.
        preview.scrollIntoView({ block: "nearest" });
    } catch (error) {
        console.error("Preview failed:", error);
        location.assign(link.href);
    }
}

/** Route clicks inside a record list to the matching behavior. */
function handleListClick(list, event) {
    const sortButton = event.target.closest("[data-sort]");
    const bulkButton = event.target.closest("[data-bulk-path]");
    const previewLink = event.target.closest("[data-preview-link]");

    if (sortButton) {
        sortByColumn(sortButton);
    } else if (bulkButton) {
        runBulkAction(list, bulkButton);
    } else if (event.target.closest("[data-clear-selection]")) {
        selectedCheckboxes(list).forEach((checkbox) => { checkbox.checked = false; });
        updateSelectionBar(list);
    } else if (previewLink && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
        event.preventDefault();
        showChangePreview(previewLink);
    }
}

/** Route control changes inside a record list to the matching behavior. */
function handleListChange(list, event) {
    if (event.target.matches("[data-submit-on-change]")) {
        event.target.form.submit();
    } else if (event.target.matches("[data-filter]")) {
        applyFilters(list);
    } else if (event.target.matches("[data-select-all]")) {
        list.querySelectorAll('[data-row]:not([hidden]) input[name="ticket_numbers"]').forEach((checkbox) => {
            checkbox.checked = event.target.checked;
        });
        updateSelectionBar(list);
    } else if (event.target.matches('input[name="ticket_numbers"]')) {
        updateSelectionBar(list);
    }
}

document.querySelectorAll("[data-record-list]").forEach((list) => {
    list.addEventListener("click", (event) => handleListClick(list, event));
    list.addEventListener("change", (event) => handleListChange(list, event));
    document.querySelector("[data-search]").addEventListener("input", () => applyFilters(list));
});

if (window.matchMedia(NARROW_SCREEN).matches) {
    document.querySelector(".console-menu").open = false;
}
// Reopen the menu on wide screens, where its toggle is hidden.
window.matchMedia(NARROW_SCREEN).addEventListener("change", (event) => {
    document.querySelector(".console-menu").open = !event.matches;
});
