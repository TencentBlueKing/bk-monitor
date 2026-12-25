<template>
  <!-- 一键检测弹窗 -->
  <t-drawer
    :visible="isShow"
    :z-index="drawerZIndex"
    class="bklog-compat-drawer collection-report-detail"
    attach="body"
    close-on-esc-keydown
    close-on-overlay-click
    :footer="false"
    size="800px"
    @close="closeReportSlider"
  >
    <template #header>
      <div>{{ $t('一键检测') }}</div>
    </template>
    <template #body>
      <div v-if="isShow" class="bklog-collection-console">{{ checkInfo }}</div>
    </template>
  </t-drawer>
</template>

<script>
import { allocateOverlayZIndex } from '@/shared/global/overlay';
import { ServicesInstance } from '@/platform/services';

  export default {
    emits: ['update:value'],

    props: {
      value: {
        type: Boolean,
        default: false,
      },
      // 检测任务id
      checkRecordId: {
        type: String,
        required: true,
      },
    },
    data() {
      return {
        drawerZIndex: undefined,
        isShow: false,
        checkInfo: '',
      };
    },
    watch: {
      isShow: {
        immediate: true,
        handler(visible) {
          if (visible) this.drawerZIndex = allocateOverlayZIndex('DRAWER');
        },
      },
      value(val) {
        if (val) {
          this.isShow = true;
          this.handleCollectorCheck();
        } else {
          this.isShow = false;
          this.checkInfo = '';
        }
      },
    },
    methods: {
      /** 获取检测信息 */
      async handleCollectorCheck(isPolling = false) {
        const res = await ServicesInstance.collect.getCheckInfos(
          {
            data: {
              check_record_id: this.checkRecordId,
            },
          },
          ...(isPolling ? [{ permissionMode: 'silent' }] : []),
        );
        if (res.data) {
          this.checkInfo = res.data.infos || '';

          if (!res.data.finished && this.isShow) {
            // 未完成检测 且 弹窗未关闭则继续请求
            setTimeout(() => {
              this.handleCollectorCheck(true);
            }, 1000);
          }
        }
      },
      closeReportSlider() {
        this.isShow = false;
        this.$emit('update:value', false);
      },
    },
  };
</script>
