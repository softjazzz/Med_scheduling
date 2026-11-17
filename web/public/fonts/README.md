# UI4 本地字体

S25沿用用户选定的Scribe UI4字体，离线随静态站点提供，不请求外部CDN，不改变npm依赖。

- Inter Variable：Fontsource `@fontsource-variable/inter` **5.3.0**，仅latin/wght/normal的原始woff2。
- Noto Sans SC Variable：Fontsource `@fontsource-variable/noto-sans-sc` **5.3.1**，原始normal/wght unicode分片和对应index.css；按实际文字按需加载。
- 原始文件只读复制自本机Scribe相同版本的已安装包，字体未修改；各子目录保留原SIL Open Font License (`OFL.txt`)。
- 更新字体应作为独立变更，核对来源、授权和回归，不随业务修改升级。
