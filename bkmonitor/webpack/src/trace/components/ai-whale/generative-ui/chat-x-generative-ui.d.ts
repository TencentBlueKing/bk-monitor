// chat-x 的 generative-ui 子路径只在 package.json exports 中声明，按 node 方式解析类型时需要在这里指向声明文件
declare module '@blueking/chat-x/generative-ui/catalog' {
  export * from '@blueking/chat-x/dist/generative-ui/agent';
}

declare module '@blueking/chat-x/generative-ui/vue' {
  export * from '@blueking/chat-x/dist/generative-ui/vue';
}
