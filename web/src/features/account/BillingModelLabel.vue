<script setup lang="ts">
import { computed } from 'vue'
import { tr } from '@/i18n'
import type { BillingModel } from './types'

const props = defineProps<{ item: BillingModel }>()
const configId = computed(() => props.item.model_config_id != null ? `nv-${props.item.model_config_id}` : '')
const name = computed(() => props.item.model_name || props.item.model || configId.value || tr('模型未记录'))
const identifiers = computed(() => [...new Set([props.item.model, configId.value])]
  .filter((id): id is string => !!id && id !== name.value))
</script>

<template>
  <div class="billing-model-label">
    <span>{{ name }}</span>
    <small v-if="identifiers.length">
      <template v-for="(id, index) in identifiers" :key="id"><span v-if="index"> · </span><span :class="{'config-id': id === configId}">{{ id }}</span></template>
    </small>
  </div>
</template>

<style scoped>
.billing-model-label { min-width: 9em; max-width: 28em; white-space: normal; overflow-wrap: anywhere; font-weight: 500; }
.billing-model-label small { display: block; margin-top: 3px; color: var(--app-text-secondary); font-size: 12px; font-weight: 400; }
.config-id { white-space: nowrap; }
</style>
