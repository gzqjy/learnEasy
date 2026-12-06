import { createMemoryHistory, createRouter, createWebHistory } from 'vue-router';
import { isMcpAppMode } from '@/api/mcpBridge';
import KnowledgeView from '@/views/KnowledgeView.vue';
import BreakthroughView from '@/views/BreakthroughView.vue';
import ExamView from '@/views/ExamView.vue';
import MistakesView from '@/views/MistakesView.vue';
import SettingsView from '@/views/SettingsView.vue';
import MobileExamView from '@/views/MobileExamView.vue';
import MobileSnapView from '@/views/MobileSnapView.vue';

const router = createRouter({
  history: isMcpAppMode() ? createMemoryHistory() : createWebHistory(),
  routes: [
    { path: '/', redirect: '/knowledge' },
    { path: '/knowledge', name: 'knowledge', component: KnowledgeView, meta: { title: '知识点梳理' } },
    { path: '/breakthrough', name: 'breakthrough', component: BreakthroughView, meta: { title: '难点提高' } },
    { path: '/exams', name: 'exams', component: ExamView, meta: { title: '试卷组卷' } },
    { path: '/mistakes', name: 'mistakes', component: MistakesView, meta: { title: '错题收集' } },
    { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '系统设置' } },
    // 移动端 H5 局域网扫码专属页面（隐藏桌面端顶栏）
    {
      path: '/m/exam/:token',
      name: 'mobile-exam',
      component: MobileExamView,
      props: true,
      meta: { title: '试卷答案解析与标错', mobile: true },
    },
    {
      path: '/m/snap/:token',
      name: 'mobile-snap',
      component: MobileSnapView,
      props: true,
      meta: { title: '手机拍照直传讲解', mobile: true },
    },
  ],
});

router.afterEach((to) => {
  document.title = to.meta?.title ? `${String(to.meta.title)} · LearnEasy v2` : 'LearnEasy v2';
});

export default router;
