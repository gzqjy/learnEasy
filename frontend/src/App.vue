<template>
  <div class="app-shell">
    <header class="topbar">
      <div class="topbar-inner">
        <div class="brand">
          <span class="brand-logo">LE</span>
          <div>
            <div class="brand-name">LearnEasy 智能教研工作台</div>
            <div class="brand-sub">天津全学段教材知识点梳理与跨册防超纲组卷系统</div>
          </div>
        </div>

        <nav class="main-nav" aria-label="主导航">
          <RouterLink to="/" class="nav-link" exact-active-class="active">教材书架</RouterLink>
          <RouterLink to="/knowledge" class="nav-link" active-class="active">讲义与专题复习</RouterLink>
          <RouterLink to="/bank" class="nav-link" active-class="active">本地题库与真题</RouterLink>
          <RouterLink to="/exams" class="nav-link" active-class="active">智能组卷工作台</RouterLink>
          <RouterLink to="/settings" class="nav-link" active-class="active">系统设置与天津配置</RouterLink>
        </nav>

        <div class="topbar-right">
          <button type="button" class="task-trigger" @click="taskStore.toggleDrawer()">
            <span>后台任务中心</span>
            <span v-if="taskStore.activeCount > 0" class="task-count-badge">
              {{ taskStore.activeCount }} 运行中
            </span>
          </button>
        </div>
      </div>

      <div v-if="taskStore.latestActiveTask" class="global-progress-strip">
        <div class="strip-inner">
          <span>
            正在执行：{{ taskStore.latestActiveTask.current_message || taskStore.latestActiveTask.stage_name }}
          </span>
          <span class="strip-percent">
            {{ Math.round(taskStore.latestActiveTask.progress_percent || 0) }}%
          </span>
        </div>
      </div>
    </header>

    <main class="main-content">
      <RouterView />
    </main>

    <TaskDrawer />
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted } from 'vue';
import { RouterLink, RouterView } from 'vue-router';
import TaskDrawer from '@/components/TaskDrawer.vue';
import { useTaskStore } from '@/stores/tasks';

const taskStore = useTaskStore();

onMounted(() => {
  void taskStore.fetchTasks();
});

onUnmounted(() => {
  taskStore.cleanupAllSubscriptions();
});
</script>

<style scoped>
.app-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}
.topbar {
  background: #ffffff;
  border-bottom: 1px solid #e2e8f0;
  position: sticky;
  top: 0;
  z-index: 200;
}
.topbar-inner {
  max-width: 1360px;
  margin: 0 auto;
  padding: 10px 24px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
}
.brand-logo {
  width: 34px;
  height: 34px;
  border-radius: 8px;
  background: linear-gradient(135deg, #2563eb, #1d4ed8);
  color: #ffffff;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-weight: 700;
  font-size: 14px;
}
.brand-name {
  font-size: 16px;
  font-weight: 700;
  color: #0f172a;
}
.brand-sub {
  font-size: 11px;
  color: #64748b;
}
.main-nav {
  display: flex;
  gap: 8px;
}
.nav-link {
  padding: 7px 14px;
  border-radius: 6px;
  font-size: 14px;
  font-weight: 500;
  color: #475569;
  text-decoration: none;
}
.nav-link:hover {
  background: #f1f5f9;
  color: #0f172a;
  text-decoration: none;
}
.nav-link.active {
  background: #eff6ff;
  color: #1d4ed8;
  font-weight: 600;
}
.task-trigger {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 7px 14px;
  border-radius: 8px;
  border: 1px solid #cbd5e1;
  background: #f8fafc;
  font-size: 13px;
  font-weight: 600;
  color: #1e293b;
  cursor: pointer;
}
.task-trigger:hover {
  background: #eff6ff;
  border-color: #93c5fd;
}
.task-count-badge {
  padding: 1px 8px;
  border-radius: 999px;
  background: #2563eb;
  color: #ffffff;
  font-size: 11px;
}
.global-progress-strip {
  background: #eff6ff;
  border-top: 1px solid #dbeafe;
  padding: 4px 24px;
  font-size: 12px;
  color: #1e40af;
}
.strip-inner {
  max-width: 1360px;
  margin: 0 auto;
  display: flex;
  justify-content: space-between;
}
.strip-percent {
  font-weight: 700;
}
.main-content {
  flex: 1;
}
</style>
