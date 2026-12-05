import { createRouter, createWebHistory } from 'vue-router';
import BookshelfView from '@/views/BookshelfView.vue';
import TextbookWorkspaceView from '@/views/TextbookWorkspaceView.vue';
import KnowledgeEditorView from '@/views/KnowledgeEditorView.vue';
import ExamStudioView from '@/views/ExamStudioView.vue';
import QuestionBankView from '@/views/QuestionBankView.vue';
import SettingsView from '@/views/SettingsView.vue';

const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/',
      name: 'bookshelf',
      component: BookshelfView,
      meta: { title: '教材书架' },
    },
    {
      path: '/textbooks/:id',
      name: 'textbook-workspace',
      component: TextbookWorkspaceView,
      props: true,
      meta: { title: '教材目录与解析校对台' },
    },
    {
      path: '/knowledge/:unitId?',
      name: 'knowledge-editor',
      component: KnowledgeEditorView,
      props: true,
      meta: { title: '知识点讲义与专题复习' },
    },
    {
      path: '/bank',
      name: 'question-bank',
      component: QuestionBankView,
      meta: { title: '本地题库与天津真题' },
    },
    {
      path: '/exams/:examId?',
      name: 'exam-studio',
      component: ExamStudioView,
      props: true,
      meta: { title: '智能组卷与精编审校工作台' },
    },
    {
      path: '/settings',
      name: 'settings',
      component: SettingsView,
      meta: { title: '系统设置与天津配置' },
    },
  ],
});

router.afterEach((to) => {
  const title = to.meta?.title ? `${String(to.meta.title)} - LearnEasy` : 'LearnEasy 教研工作台';
  document.title = title;
});

export default router;
