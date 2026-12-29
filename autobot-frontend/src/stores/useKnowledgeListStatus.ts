// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * What the Manage list can honestly claim about itself (#17530): it is a server read, so it is
 * stale after a failed re-read and truncated when the server held more than was fetched. Its
 * categories are a second read with their own answer (#22356).
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'

export const useKnowledgeListStatus = defineStore('knowledgeListStatus', () => {
  /** The server gave the list at least once. Until then an empty list is not a fact (#23994, #23995). */
  const read = ref(false)
  const stale = ref(false)
  const truncated = ref(false)
  /** The server gave no categories, or could not count them: a 0 or an empty list is then not a fact. */
  const categoriesDegraded = ref(false)

  function loaded(wasTruncated: boolean) {
    read.value = true
    stale.value = false
    truncated.value = wasTruncated
  }
  function failed() {
    stale.value = true
  }
  function categoriesRead(wasDegraded: boolean) {
    categoriesDegraded.value = wasDegraded
  }
  return { read, stale, truncated, categoriesDegraded, loaded, failed, categoriesRead }
})
