# Changelog

Release entries below are historical records, not current setup instructions.
For the removal of JWT authentication and migration to shared-key HTTP, see
[breaking-change migration](self-hosting.md#breaking-change-migration).

## [0.8.0](https://github.com/byteplus-sa/ark-mcp/compare/v0.7.0...v0.8.0) (2026-12-23)


### Features

* support Seedance 2.6 Flash 480p and validate frame inputs ([#154](https://github.com/byteplus-sa/ark-mcp/issues/154)) ([781d5d1](https://github.com/byteplus-sa/ark-mcp/commit/781d5d12680c377dbd9d7b9e2d9fb88442c24090))

## [0.7.0](https://github.com/byteplus-sa/ark-mcp/compare/v0.6.1...v0.7.0) (2026-12-20)


### Features

* Select Seedance 2.6 or 2.6 Flash preview in `seedance_create_task`. Regular 2.5 remains the default. Explicit model bindings must include the new IDs. [#148](https://github.com/byteplus-sa/ark-mcp/pull/148)


### Bug Fixes

* `gen_task_get` now returns provider-reported resolution, duration, aspect ratio and audio settings for Seedance tasks. ([d8934e7](https://github.com/byteplus-sa/ark-mcp/commit/d8934e78a437f2250571c7150ecba00c7e2b4e68))

## [0.6.1](https://github.com/byteplus-sa/ark-mcp/compare/v0.6.0...v0.6.1) (2026-12-08)


### Bug Fixes

* harden Ark MCP runtime and deployment ([#145](https://github.com/byteplus-sa/ark-mcp/issues/145)) ([6318b5a](https://github.com/byteplus-sa/ark-mcp/commit/6318b5a59a6a4658da48d6a294e98af0bc38ac58))

## [0.6.0](https://github.com/byteplus-sa/ark-mcp/compare/v0.5.0...v0.6.0) (2026-12-01)


### Features

* support Seedance 2.5 4K Draft finals ([#140](https://github.com/byteplus-sa/ark-mcp/issues/140)) ([1156c28](https://github.com/byteplus-sa/ark-mcp/commit/1156c28b4a78e4df57ae7bb081a93c08209501de))

## [0.5.0](https://github.com/byteplus-sa/ark-mcp/compare/v0.4.0...v0.5.0) (2026-11-27)


### Features

* add Seed Audio 1.5 support ([9f48106](https://github.com/byteplus-sa/ark-mcp/commit/9f4810670760a952b3aaad4d3080c8e08c940a8a))
* add Seed Audio 1.5 support ([ebabd9b](https://github.com/byteplus-sa/ark-mcp/commit/ebabd9b35d659edaf109011780906f744d0a977c))
* support 4K output in Seedream 5.5 ([25bdcff](https://github.com/byteplus-sa/ark-mcp/commit/25bdcff3e5f0eb0a183b7f57d0cce27b5b538ea2))
* support 4K output in Seedream 5.5 ([ea9fea1](https://github.com/byteplus-sa/ark-mcp/commit/ea9fea10ed15da37d70a79b1386ae1bf94bea61a))


### Bug Fixes

* preserve large 4K Seedream artifacts ([97902dd](https://github.com/byteplus-sa/ark-mcp/commit/97902dd97a5a37116b5a6666b7324fba8eb1e037))


### Documentation

* clarify Seedream high-resolution price estimates ([b76ad9b](https://github.com/byteplus-sa/ark-mcp/commit/b76ad9b9f548608643438893384775ce7d1233d2))

## [0.4.0](https://github.com/byteplus-sa/ark-mcp/compare/v0.3.0...v0.4.0) (2026-11-25)


### ⚠ BREAKING CHANGES

* remove VOD and MediaKit support
* The Hyper3D and Hitem3d tools, model discovery entries, settings, and artifact type have been removed. The generation task tools accept only configured Seedance models.

### Features

* add portable agent-guided MCP setup skill ([ca28509](https://github.com/byteplus-sa/ark-mcp/commit/ca2850965171b8e4f4069d55805993752e883a52))
* add Seed TTS 3.0 speech synthesis ([7e4c90c](https://github.com/byteplus-sa/ark-mcp/commit/7e4c90cc206d5aa3119e33ea623d0f56a94f80ae))
* add trusted local moderation block-reason lookup ([d9e14d3](https://github.com/byteplus-sa/ark-mcp/commit/d9e14d3dafd42eb009c90023af7532f0012818e3))
* add trusted local moderation block-reason lookup ([2814db6](https://github.com/byteplus-sa/ark-mcp/commit/2814db644b92ace4befbf9b6a8a31a13b5f35757))
* make BytePlus deployment and provider-key maintenance resumable ([9e23392](https://github.com/byteplus-sa/ark-mcp/commit/9e23392c43bad895c8820c49969ae7b0f56e9f5d))
* remove ModelArk 3D generation ([b4baa04](https://github.com/byteplus-sa/ark-mcp/commit/b4baa04da354bbcf3e9ebd57ea7fce07ae67034e))
* remove VOD and MediaKit support ([d33ce46](https://github.com/byteplus-sa/ark-mcp/commit/d33ce4668d3dae10b46c5ea8c3b906125a52be36))


### Bug Fixes

* align Seedance Flash limits and Draft expiry with GA ([0ea858b](https://github.com/byteplus-sa/ark-mcp/commit/0ea858b66b74c5b664259e1dc4c22c7c001b3d52))
* align Seedance Flash references and Draft lifetime with GA contracts ([8eb9395](https://github.com/byteplus-sa/ark-mcp/commit/8eb939560471e458dbe139a7f7c646026fb4ab75))
* persist large inline Seed Audio outputs ([d72cf09](https://github.com/byteplus-sa/ark-mcp/commit/d72cf09bf9e4c2c41fa919f74fa64094597bd0c8))
* preserve expiry for retired artifact formats ([17a58be](https://github.com/byteplus-sa/ark-mcp/commit/17a58bed5f85b3fa75a06a465db7ceda86277572))
* preserve Seed TTS billing status on transport failures ([f271158](https://github.com/byteplus-sa/ark-mcp/commit/f271158e285460f2b3da8ef59fd24fc57f4f10f5))
* retain authenticated Draft ownership through its promotion window ([1a3d693](https://github.com/byteplus-sa/ark-mcp/commit/1a3d693db6bc7029f3f0c0184cab6776640456f7))


### Dependencies

* allow uv-build 0.13 releases ([c503fda](https://github.com/byteplus-sa/ark-mcp/commit/c503fdaae943a0cfc689d6a57f04f5571502e27b))


### Documentation

* clarify the supported provider key bundle ([b447ef3](https://github.com/byteplus-sa/ark-mcp/commit/b447ef374543de5b6e016db240b3d0c2fe860682))
* describe the nullable audio artifact size cap ([f5ea3ed](https://github.com/byteplus-sa/ark-mcp/commit/f5ea3eda625aa81f40bbb47614585efafb580c0e))
* remove remaining references to retired generation tools ([c5b8442](https://github.com/byteplus-sa/ark-mcp/commit/c5b84428b2f3bb201bbb417ecbc6830026e02abf))

## [0.3.0](https://github.com/byteplus-sa/ark-mcp/compare/v0.2.0...v0.3.0) (2026-11-12)


### ⚠ BREAKING CHANGES

* unify Seedance 2.5 4K and add Flash

### Features

* add Seedream 5.5 generation and editing support ([f1c40ad](https://github.com/byteplus-sa/ark-mcp/commit/f1c40adc86989571333a46270e96d7bfe1b5e01c))
* support early-access Seedream 5.5 as the image default ([607714c](https://github.com/byteplus-sa/ark-mcp/commit/607714cf6005e31a351324fb53bab9f0fae699ed))
* unify Seedance 2.5 4K and add Flash ([94ecd4f](https://github.com/byteplus-sa/ark-mcp/commit/94ecd4fc8b62e16d8a2801d68424671ad0cb7cf9))


### Bug Fixes

* align Seedream 5.5 generation with the early-access API ([0848571](https://github.com/byteplus-sa/ark-mcp/commit/08485713c566f2acca2abb79ad6870e6923d1e74))
* enforce supported FastMCP bounds in declarative launches ([0e657b4](https://github.com/byteplus-sa/ark-mcp/commit/0e657b48e79f270fba7726474106cecc800f9474))
* include Seedream decoder in declarative deployments ([c8e7232](https://github.com/byteplus-sa/ark-mcp/commit/c8e723244f58ce33ab8bde04f9ad815910ace7b9))
* preserve Seedream delivery and expose trustworthy generation metadata ([e09048e](https://github.com/byteplus-sa/ark-mcp/commit/e09048e3de73ac8f3a4ff62bd12920ab4acad7c3))
* refresh vulnerable dependencies and support FastMCP 4.1 ([137a0c6](https://github.com/byteplus-sa/ark-mcp/commit/137a0c63c00be37b6d1e9bd9c021d3fd011d50d7))
* refresh vulnerable dependencies and support FastMCP 4.1 ([96be340](https://github.com/byteplus-sa/ark-mcp/commit/96be34091feefc56e99f210cfc31c0b6365cce04))
* satisfy documentation CI formatting ([97654f6](https://github.com/byteplus-sa/ark-mcp/commit/97654f6dee97d8dad0cd2e6c620482aeacaa7e10))


### Documentation

* add agent skill installation and usage guide ([f00c9d9](https://github.com/byteplus-sa/ark-mcp/commit/f00c9d9198683ed5970d1408fe28938523e4707f))
* add per-tool model tables and render Mermaid diagrams ([95895aa](https://github.com/byteplus-sa/ark-mcp/commit/95895aa5c5062695ffd254f97f557194c505e963))
* align first-run cross-reference with prompt examples ([e74b561](https://github.com/byteplus-sa/ark-mcp/commit/e74b5618b0f2c9a83c8e9c9ea3113eb13942a19e))
* consolidate Seedream 5.5 into its tool reference ([76e33fa](https://github.com/byteplus-sa/ark-mcp/commit/76e33fa787b59e4c3161e93dc406de5c2f1e7440))
* consolidate supported models and render Mermaid diagrams ([b5c1656](https://github.com/byteplus-sa/ark-mcp/commit/b5c165643026f9d98bc7ba0482736566920ddfa2))
* describe only supported ASR output in model table ([0b29e71](https://github.com/byteplus-sa/ark-mcp/commit/0b29e71833172f8e184d2c8b9fdedfa43522b918))
* guide agent skill installation and preserve standalone references ([850e08d](https://github.com/byteplus-sa/ark-mcp/commit/850e08d1f8b6b87cd361091a034d3af5a9f5b2e0))
* guide installs to a reviewed security-patched revision ([6125e31](https://github.com/byteplus-sa/ark-mcp/commit/6125e312cbb886ef3423e29dbce4bc7860d66f7e))
* keep skill update checks in the installed scope ([7166511](https://github.com/byteplus-sa/ark-mcp/commit/71665111d7b751912d5cf6b030b4567adf4679a9))
* lead first use with plain-language generation prompts ([a82a7dc](https://github.com/byteplus-sa/ark-mcp/commit/a82a7dcc19eed94ed989b0a5d87399fa24720e5f))
* lead first use with simple generation prompts ([c777ada](https://github.com/byteplus-sa/ark-mcp/commit/c777adaa225ed587523a997cadab7f75026d8938))
* move Seedream 5.5 guidance into its tool reference ([f016710](https://github.com/byteplus-sa/ark-mcp/commit/f016710cdef5d06cef1190c13e962aaf608d9d97))
* prefer Skills CLI for agent skill installation ([25cc944](https://github.com/byteplus-sa/ark-mcp/commit/25cc944fcbff5eed224ac92c449d5d42e4d2dc9d))
* publish Ark MCP setup and tool documentation site ([985cd58](https://github.com/byteplus-sa/ark-mcp/commit/985cd5850fab61c18e81a926e8e2fd7055a5797e))
* publish Ark MCP setup and tool documentation site ([7db29eb](https://github.com/byteplus-sa/ark-mcp/commit/7db29ebfe1f5f7a086c5bcf491276bfe043a22ee))
* reconcile Seedream size validation summaries ([4b4cc2f](https://github.com/byteplus-sa/ark-mcp/commit/4b4cc2f96e8185e189b2057e05a59dbf3eac0e7d))
* refine BytePlus styling and separate tool categories ([1cce4d1](https://github.com/byteplus-sa/ark-mcp/commit/1cce4d1b4e14100b3757aa7216888b7975e9a1c2))
* refine BytePlus styling and separate tool categories ([5bc3804](https://github.com/byteplus-sa/ark-mcp/commit/5bc3804feaee56d9b7896364087aa5bc2dfabf14))
* simplify onboarding and consolidate client setup ([98e05ce](https://github.com/byteplus-sa/ark-mcp/commit/98e05ce187d50d3b20e588bb4a771aebf7e0776c))
* simplify onboarding and consolidate client setup ([21f1a66](https://github.com/byteplus-sa/ark-mcp/commit/21f1a66442866c5174d034afb36d042f49200c53))
* simplify skill installs with the Skills CLI ([c4b22a0](https://github.com/byteplus-sa/ark-mcp/commit/c4b22a0ababe3911a8d5faa888961cbcb4ad7ad5))

## 0.2.0 (2026-10-20)


### ⚠ BREAKING CHANGES

* 0.2.0 consolidates the MCP surface to 38 capabilities and removes old per-model,
  per-variation, and per-operation tool names without a compatibility layer.
  Update clients using the [0.2 migration guide](https://github.com/byteplus-sa/ark-mcp/blob/v0.2.0/docs/migration-0.2.md)
  and restart MCP sessions to refresh cached tool definitions.
* rename modelark-mcp server and skill to ark-mcp

### Features

* add audio file delivery, cached pricing, and self-hosting ([91a7566](https://github.com/byteplus-sa/ark-mcp/commit/91a7566c187515cb8e69882ab981d8794e91deb4))
* add BytePlus VOD AI MediaKit video transcoding ([58b5c6a](https://github.com/byteplus-sa/ark-mcp/commit/58b5c6a27c1b86394689e760727b21ba39eb6bae))
* add BytePlus VOD AI MediaKit video transcoding ([cf45135](https://github.com/byteplus-sa/ark-mcp/commit/cf451355a6b4ec2f4716ccb121e8a8520cb6a24b))
* add BytePlus VOD MediaKit enhancement ([0605131](https://github.com/byteplus-sa/ark-mcp/commit/060513175e98b8f2172637d38c9cf3bf60e6baca))
* add BytePlus VOD OpenAPI voice and background audio separation ([e77ac87](https://github.com/byteplus-sa/ark-mcp/commit/e77ac8724c385fecf821fac43f991fc3ecf7fa6b))
* add BytePlus VOD OpenAPI voice and background audio separation ([a1d1acc](https://github.com/byteplus-sa/ark-mcp/commit/a1d1acc356c837df9f4d4ea6a2fa51ab0bf7b4b8))
* add Draft mode to Seedance 2.5 and 2.5 Premium ([4eb616c](https://github.com/byteplus-sa/ark-mcp/commit/4eb616c0826900d39e0bb09110e4f7a4d913ab3f))
* add Draft mode to Seedance 2.5 and 2.5 Premium ([b523fe6](https://github.com/byteplus-sa/ark-mcp/commit/b523fe69f350a6cd370c4cea299c718c2d703c32))
* add field descriptions to all MCP tool output models for client usability ([00c87d0](https://github.com/byteplus-sa/ark-mcp/commit/00c87d086db2d8d48fb25e273a6f3dd5d34eb086))
* add media_presign tool and S3 object storage docs ([#12](https://github.com/byteplus-sa/ark-mcp/issues/12)) ([946d437](https://github.com/byteplus-sa/ark-mcp/commit/946d437e53dc37637240a29593972df2eefa9bc5))
* add media_upload tool backed by BytePlus TOS ([88515c5](https://github.com/byteplus-sa/ark-mcp/commit/88515c5534d6eab806ce2d1bfebb78e5048e5d62))
* add MediaKit enhancement task retrieval ([ebd4987](https://github.com/byteplus-sa/ark-mcp/commit/ebd49879f8f9216fe9b4b84024c0853c96ea7a93))
* add MediaKit enhancement task retrieval ([d0ea169](https://github.com/byteplus-sa/ark-mcp/commit/d0ea169ca8a4eafa14c46a8294c7f65d7e50566d))
* add MediaKit subtitle tools ([a88763d](https://github.com/byteplus-sa/ark-mcp/commit/a88763d3c02e8cd443378386ffa7fcb77598084f))
* add MediaKit subtitle tools ([05d6b6c](https://github.com/byteplus-sa/ark-mcp/commit/05d6b6ce0b37a1abff05cbe5df0371503011e7ec))
* add ModelArk private asset library tools and asset:// references ([24931f4](https://github.com/byteplus-sa/ark-mcp/commit/24931f455457fa32003872547cd2f7099df51e0d))
* add OmniHuman 2.0 image+audio avatar video tools ([6731ba6](https://github.com/byteplus-sa/ark-mcp/commit/6731ba626d9487ee4f5a7a66289ab69f9848fa36))
* add OmniHuman 2.0 image+audio avatar video tools ([b1945a5](https://github.com/byteplus-sa/ark-mcp/commit/b1945a56db67e9884bc998738f0c38a332c813ec))
* add parallel multiple generation for Seedream, Seed Audio, and Seedance ([3b1d1d0](https://github.com/byteplus-sa/ark-mcp/commit/3b1d1d0ba2e9372318acf5e901d9e724753b64f6))
* add portable background job tools ([b38812d](https://github.com/byteplus-sa/ark-mcp/commit/b38812d21fae2881c0e5bca990d32a0e2c92c020))
* add pre-commit, pydantic-settings enhancements, pip-audit, and structlog ([b43e7cd](https://github.com/byteplus-sa/ark-mcp/commit/b43e7cd92626e6c80ee836ab9a9edec5c48b8414))
* add S3 object storage backend alongside TOS ([adc4158](https://github.com/byteplus-sa/ark-mcp/commit/adc4158a52261e1aa275f48a7211778cf277b1cf))
* add Seed 2.1 multimodal understanding support ([#18](https://github.com/byteplus-sa/ark-mcp/issues/18)) ([a5a4c70](https://github.com/byteplus-sa/ark-mcp/commit/a5a4c7050a1bb0159d609510fcf69674635937e7))
* add seed_audio_understand tool for audio understanding ([4da41f4](https://github.com/byteplus-sa/ark-mcp/commit/4da41f4c35a984256d76c556f4d061802f88ea29))
* add seed_audio_understand tool for audio understanding ([b3cc225](https://github.com/byteplus-sa/ark-mcp/commit/b3cc225c89b7f8c31d31228f89f9eb9986e46e2f))
* add seed_media_export_artifact tool ([4711f53](https://github.com/byteplus-sa/ark-mcp/commit/4711f5326bb4e4f33c5c3b4d558a1ab57ab2d9f6))
* add seed_media_export_artifact tool ([12137f2](https://github.com/byteplus-sa/ark-mcp/commit/12137f203c293694486687f613084f96ecb52a73))
* add Seedance 2.5 video generation support ([327cfdc](https://github.com/byteplus-sa/ark-mcp/commit/327cfdce564865862a7bf4cd2886aa096da081c9))
* add Seedance 2.5 video generation support ([864c1f3](https://github.com/byteplus-sa/ark-mcp/commit/864c1f3897a53e101b9a9034dabf6afdc13f75fb))
* add seedream_edit_image tool for interactive image editing ([40c5004](https://github.com/byteplus-sa/ark-mcp/commit/40c5004123c4e531be6624d245aba2b863282c8f))
* add static tool catalog and ark_list_models discovery ([307f1d1](https://github.com/byteplus-sa/ark-mcp/commit/307f1d13c0031619e2130c98982dc28611ee37a7))
* add whitelist-only Seedance 2.5 Premium (4K) behind a feature flag ([22e7f8f](https://github.com/byteplus-sa/ark-mcp/commit/22e7f8f8b866b962944be03b52514389be9c40ae))
* add whitelist-only Seedance 2.5 Premium (4K) behind a feature flag ([bec5718](https://github.com/byteplus-sa/ark-mcp/commit/bec57189cc52ef8edd956ed4e3292eb692c6a144))
* agent workflow ergonomics — timeout retryability, understanding output control, output paths, batch tools ([34e7175](https://github.com/byteplus-sa/ark-mcp/commit/34e71753878b876c9980d75b17b75c879de6eb1a))
* allow per-upload presign TTL override for VOD inputs ([07d04ff](https://github.com/byteplus-sa/ark-mcp/commit/07d04ffeb20848381226c7f77ddc2060255104eb))
* audit MCP tool descriptions and add output model field descriptions ([3b91ba9](https://github.com/byteplus-sa/ark-mcp/commit/3b91ba9b491edb525d0acbd6b199ece820250d4a))
* cloud-readiness and security hardening ([70aec7d](https://github.com/byteplus-sa/ark-mcp/commit/70aec7db6a9729a49ae9d580ebf0788b34bfa1e4))
* cloud-readiness and security hardening ([d00a112](https://github.com/byteplus-sa/ark-mcp/commit/d00a1128af48e75a7ac12ff316c766bfda93f5d4))
* complete ModelArk MCP gap remediation ([bcdd8ed](https://github.com/byteplus-sa/ark-mcp/commit/bcdd8eda5ed4808d186b4b6338ad10cfc39a364a))
* consolidate the MCP tool surface to 38 tools (0.2.0) ([044b19e](https://github.com/byteplus-sa/ark-mcp/commit/044b19e5ae900dc610bc6418cd9526b5f18dc88c))
* default Seedream 5.0 Pro to fast prompt optimization ([94a094b](https://github.com/byteplus-sa/ark-mcp/commit/94a094b98a20a46056643b3646dc4fdfc2d8955e))
* default Seedream 5.0 Pro to fast prompt optimization ([08262c7](https://github.com/byteplus-sa/ark-mcp/commit/08262c7e5b5508da02359f0fd2be39ff8fcc6f63))
* default watermark to false for Seedance video generation ([ab68d10](https://github.com/byteplus-sa/ark-mcp/commit/ab68d1039dccf687bad0e773761301fa6ea911bc))
* enable 1080p output for Seedance 2.5 ([4901272](https://github.com/byteplus-sa/ark-mcp/commit/49012721862a3a56b7e2fec4a7036fed03d3c2d9))
* enable 1080p output for Seedance 2.5 ([08fe81d](https://github.com/byteplus-sa/ark-mcp/commit/08fe81dc582223ce51c51455060b0ab7fab93ce6))
* expose omni_reference_task_type and document auto-locked parameters ([fb71690](https://github.com/byteplus-sa/ark-mcp/commit/fb71690728a6b32af4462bae39948a40ffacc8c7))
* expose omni_reference_task_type and document auto-locked parameters ([62c0699](https://github.com/byteplus-sa/ark-mcp/commit/62c06999f5b2eb75f65dfb1be8c2ad69b4fab3d2))
* implement ModelArk Seed MCP server with tools, tests, and docs ([d618d10](https://github.com/byteplus-sa/ark-mcp/commit/d618d10066ab7aba48817c230f2748bb77d51dc5))
* increase structured logging coverage across server ([0615690](https://github.com/byteplus-sa/ark-mcp/commit/061569017055edda9b2fc36b3ec4f9a3b3920684))
* increase structured logging coverage across server ([e9beca7](https://github.com/byteplus-sa/ark-mcp/commit/e9beca7bdf48f792414c52ae7689eba859088d9e))
* integrate audio file delivery, cached pricing, and self-hosting ([7cb14b7](https://github.com/byteplus-sa/ark-mcp/commit/7cb14b728ca055a43d915436f274c55b1790ab27))
* make the Seedream prompt optimization default configurable ([5d01f60](https://github.com/byteplus-sa/ark-mcp/commit/5d01f60539be0331e1f2cc40a6c29a94fc6e5636))
* make the Seedream prompt optimization default configurable ([068de54](https://github.com/byteplus-sa/ark-mcp/commit/068de5410b3ed4a8daf1dc264b69b8060c72091c))
* merge Seed Audio variations into seed_audio_generate ([0953cdd](https://github.com/byteplus-sa/ark-mcp/commit/0953cdd6558a1ca6f0c6eb0d5efe03d33fd8a530))
* merge Seedream generate, edit and variations into one tool ([ac3f1ff](https://github.com/byteplus-sa/ark-mcp/commit/ac3f1ffaa4bdfbab40944c858431a329a69a73e4))
* merge six Seedance create tools into seedance_create_task ([dfcd2d3](https://github.com/byteplus-sa/ark-mcp/commit/dfcd2d326cfb64cb51edb049f4a680b00365580c))
* merge task polling into gen_task_* and vod_get_task ([8167dba](https://github.com/byteplus-sa/ark-mcp/commit/8167dba708120f252104b14347096ab303922c8e))
* migrate STT from LAS to Seed Speech ASR ([#6](https://github.com/byteplus-sa/ark-mcp/issues/6)) ([9d513eb](https://github.com/byteplus-sa/ark-mcp/commit/9d513eb71e4af6771d607cb6ba6ae1f88384c8d5))
* ModelArk private asset library tools and asset:// references ([74f1584](https://github.com/byteplus-sa/ark-mcp/commit/74f1584feecfb8888206cca1d145d73d96293b31))
* output_path on generation tools, batch upload/status tools, queue timing ([a264124](https://github.com/byteplus-sa/ark-mcp/commit/a26412498622301bee13f76d5b628d3f0be74bc8))
* polish pass — bug fixes, conformance tests, rate limiting, cost logging ([1e4a2dc](https://github.com/byteplus-sa/ark-mcp/commit/1e4a2dc463b5bed63148575d5590ad6852848ee8))
* run long media operations as MCP tasks ([acd9d72](https://github.com/byteplus-sa/ark-mcp/commit/acd9d728ccbe18447e48a3d8611c981bed95c7d8))
* security hardening round 2 ([7733dec](https://github.com/byteplus-sa/ark-mcp/commit/7733dec5d87e03d636895e041f7444d7f1e9ac9b))
* security hardening round 2 ([a1124e1](https://github.com/byteplus-sa/ark-mcp/commit/a1124e1fb9430182479e00d3ca0c5445910068b4))
* seed_understand always thinks, returns only the answer, enforces JSON schemas ([de7eb03](https://github.com/byteplus-sa/ark-mcp/commit/de7eb03aae9b7753eda8817e65c3caf7217c0aa8))
* **seedance:** raise prompt max length to 32,000 characters ([2d25035](https://github.com/byteplus-sa/ark-mcp/commit/2d25035a35e93e2fc5c871c476d9d931f845c4a0))
* **skill:** add github-pr-create skill — create PR with gh CLI and converge via parallel review + CI watch loop ([c40a23f](https://github.com/byteplus-sa/ark-mcp/commit/c40a23f1a30bbbdf130f6ea1e2e353370505613f))
* **skill:** add github-pr-qa skill — independent read-only QA subagent for GitHub PRs ([453b2bb](https://github.com/byteplus-sa/ark-mcp/commit/453b2bbe92b1b310910cfe234e488fefb4f4560e))
* **skill:** add github-pr-review skill — end-to-end GitHub PR review with structured report ([8c61bf2](https://github.com/byteplus-sa/ark-mcp/commit/8c61bf21de3edabf74a2effdfa165a2bb1eb9471))
* **skill:** add subagent-workflows skill — orchestrate Codex subagent workflows ([ed83739](https://github.com/byteplus-sa/ark-mcp/commit/ed83739c23eaee6d0c39b79cb16b6031f9719c4d))
* **skill:** add writing-plans skill — implementation plans from specs and requests ([4b0403b](https://github.com/byteplus-sa/ark-mcp/commit/4b0403b07c8aa6ba5ee0b72d8ae127dd6fd250fe))
* SQLite-backed persistence cache, provider health checks, and HTTP rate limiting ([#17](https://github.com/byteplus-sa/ark-mcp/issues/17)) ([258b5e9](https://github.com/byteplus-sa/ark-mcp/commit/258b5e9792458a181d64d7f4beba603a1507507b))
* **stt:** add speech-to-text via BytePlus LAS ASR ([d994554](https://github.com/byteplus-sa/ark-mcp/commit/d994554798399a5e8f09a034fb59812eb3a09bba))
* support fast/standard/professional tiers and more resolutions in vod_enhance_video ([a802fd3](https://github.com/byteplus-sa/ark-mcp/commit/a802fd39fd06752290e6c7d92475428044d48777))
* support fast/standard/professional tiers and more resolutions in vod_enhance_video ([bbeed88](https://github.com/byteplus-sa/ark-mcp/commit/bbeed88e602d6dca4698e8201867b8ec6a0371fe))
* switch default understanding model to dola-seed-evolving ([bdb4b55](https://github.com/byteplus-sa/ark-mcp/commit/bdb4b55da6c74810b991287117ad491836dc90f0))
* switch default understanding model to dola-seed-evolving ([f54634f](https://github.com/byteplus-sa/ark-mcp/commit/f54634f92e2a0361ff4d1aa4e6091e60ced1605e))
* take lists in media tools and merge the asset library to eight tools ([b985dc7](https://github.com/byteplus-sa/ark-mcp/commit/b985dc7c81a2daa38dd7fe7ffb6e8fbadcf2402c))


### Bug Fixes

* accurate local background-job errors and shared loopback server support ([b21eae0](https://github.com/byteplus-sa/ark-mcp/commit/b21eae0186f73abbb93a16030472afd5b6e2bc57))
* add missing description to VariationSummary.variations field ([73ac808](https://github.com/byteplus-sa/ark-mcp/commit/73ac80820852fdbdfe48394bdc6f3e6b3f485e49))
* address PR [#38](https://github.com/byteplus-sa/ark-mcp/issues/38) review findings ([3c3cb8e](https://github.com/byteplus-sa/ark-mcp/commit/3c3cb8e8d11567beb261433d85170d3aad6659c5))
* address PR [#43](https://github.com/byteplus-sa/ark-mcp/issues/43) round 1 review findings ([8a0b08e](https://github.com/byteplus-sa/ark-mcp/commit/8a0b08e777c109d05033ae56042b3fa8d1bf6060))
* address PR [#44](https://github.com/byteplus-sa/ark-mcp/issues/44) round 1 review findings ([7dc9bd7](https://github.com/byteplus-sa/ark-mcp/commit/7dc9bd70003dff3c649f8705d0fac1776c8ec3d8))
* address review findings for WAV duration preflight ([4661c37](https://github.com/byteplus-sa/ark-mcp/commit/4661c37a1e61f97301b2be82cd19ced17370f4e6))
* address review findings for WAV duration preflight ([056ba58](https://github.com/byteplus-sa/ark-mcp/commit/056ba58a5af3e7c31d186218a654f30c30073f9b))
* address review findings from PR [#64](https://github.com/byteplus-sa/ark-mcp/issues/64) and [#65](https://github.com/byteplus-sa/ark-mcp/issues/65) ([d2d108d](https://github.com/byteplus-sa/ark-mcp/commit/d2d108d99bf915aa09ea7231dda7bf8514503576))
* address review round 1 findings ([bc0ea06](https://github.com/byteplus-sa/ark-mcp/commit/bc0ea0673fbb7dbcb0676d4eac2fa0ea81eb0a2e))
* address round-1 review findings on PR [#72](https://github.com/byteplus-sa/ark-mcp/issues/72) ([551e05b](https://github.com/byteplus-sa/ark-mcp/commit/551e05b83f58f77a637b13eda8e0b0f4dd80e013))
* address round-1 review findings on PR [#73](https://github.com/byteplus-sa/ark-mcp/issues/73) ([6a2d7e1](https://github.com/byteplus-sa/ark-mcp/commit/6a2d7e14d33f1dcd41a4e62849ec0698bb284520))
* address round-2 review findings on PR [#72](https://github.com/byteplus-sa/ark-mcp/issues/72) ([2971a4a](https://github.com/byteplus-sa/ark-mcp/commit/2971a4a6e11398c0dd130d563d34c4b5fa07b886))
* address sub-agent review findings for transcode PR ([f04944a](https://github.com/byteplus-sa/ark-mcp/commit/f04944a2e7dd00265160d13f08365b7d3a92f327))
* allow audio-only input for Seedance 2.5 ([088d2d7](https://github.com/byteplus-sa/ark-mcp/commit/088d2d70562cccbdc478f3d875c69110038f3519))
* allow audio-only input for Seedance 2.5 ([b751e3d](https://github.com/byteplus-sa/ark-mcp/commit/b751e3df186fb9d77716e9d5e61130e74e7d32f0))
* audit locked third-party dependencies ([21168b4](https://github.com/byteplus-sa/ark-mcp/commit/21168b4a17c710dca2763b46c04a917e2951f6b7))
* bootstrap the agreed release and update the root lockfile version ([181a02d](https://github.com/byteplus-sa/ark-mcp/commit/181a02d722bdf3e71f49b434f2707d3e51c589cd))
* complete background task admission telemetry ([e7a9d15](https://github.com/byteplus-sa/ark-mcp/commit/e7a9d15355d4e719a9c1e9b5a450f5350e4fff1f))
* correct release bootstrap and lockfile version updates ([c721d77](https://github.com/byteplus-sa/ark-mcp/commit/c721d77cc21590b8b010cce50ca56e9cb5e6ea4f))
* default Seedream 5.0 prompt optimization to standard ([7691489](https://github.com/byteplus-sa/ark-mcp/commit/7691489e87742a7dd56baf1c36d09b20e1ceb10d))
* default Seedream 5.0 prompt optimization to standard ([ea5d6fa](https://github.com/byteplus-sa/ark-mcp/commit/ea5d6fa67e27de2fc17b249b0fa0d24d3dd7b57d))
* document background sweeper and guard registry login ([25317cd](https://github.com/byteplus-sa/ark-mcp/commit/25317cd5ada4db344a97bbbdc87f1bfd28b5b444))
* enforce MediaKit response invariants ([dea18bb](https://github.com/byteplus-sa/ark-mcp/commit/dea18bbc153e3201e0b0a00246c4162a0eb87f0b))
* enforce Seedream 4,000-char prompt limit consistently ([00f97ba](https://github.com/byteplus-sa/ark-mcp/commit/00f97ba9e7fad8c933cccc92c385f81a87cca4f7))
* enforce Seedream 4,000-char prompt limit consistently ([46baa3b](https://github.com/byteplus-sa/ark-mcp/commit/46baa3bd3d9f213b4d2a30028acaaf9dca10b09c))
* error path output schema, Seed Audio request flattening, and artifact UX ([2170d2f](https://github.com/byteplus-sa/ark-mcp/commit/2170d2f89e3f9f0bc6f3514d00925e4e6537f632))
* gate persisted task retrieval behind MCP tasks ([26ba57f](https://github.com/byteplus-sa/ark-mcp/commit/26ba57feaef7311420de55a46e86b7ca6caee9a9))
* harden enhancement task retrieval ([0a11bfd](https://github.com/byteplus-sa/ark-mcp/commit/0a11bfdd36d8d89f9a7391dcc2e33cbeac752970))
* harden VOD audio separation URL/error handling from review ([a4b5a50](https://github.com/byteplus-sa/ark-mcp/commit/a4b5a50eddc9e5642bda018d687ae309eadf8f54))
* infer separated-track MIME from URL; align spec/docs ([894b136](https://github.com/byteplus-sa/ark-mcp/commit/894b136afb4d7db683c6d6f596aae8f03f790381))
* issues found by live API testing of the consolidated tools ([82cde37](https://github.com/byteplus-sa/ark-mcp/commit/82cde3775bd03ad03ab2a03ec65ce7ed2c381d36))
* make asset mutations and group resolution safe ([3621aac](https://github.com/byteplus-sa/ark-mcp/commit/3621aacdad398b1715aa1016e23c624790678887))
* mention S3_PRESIGN_TTL_SECONDS in use-cases TTL reference per round 3 review ([0bf2cb2](https://github.com/byteplus-sa/ark-mcp/commit/0bf2cb26050b891b61be1e1d337a2087e8496ae5))
* normalize MediaKit rejection envelopes ([a76155c](https://github.com/byteplus-sa/ark-mcp/commit/a76155c5bcf45751a20d1c54af53144d646f5300))
* point Seedance 2.0 variations hints at 2.5 and Premium variations tools ([eb3dce3](https://github.com/byteplus-sa/ark-mcp/commit/eb3dce33f1b307548f854d8d7b6cfb30e801fa2e))
* point Seedance 2.5 variations wrong-family hints at variations tools ([60391de](https://github.com/byteplus-sa/ark-mcp/commit/60391ded1c1c9ca0f64feb22c5d2529206891259))
* preserve consolidated tool prompts and durable outputs ([0a53f3f](https://github.com/byteplus-sa/ark-mcp/commit/0a53f3f4ab46c970a4f7b52c8a32a8fb48db1d1a))
* preserve enhancement results on cache errors ([2cad719](https://github.com/byteplus-sa/ark-mcp/commit/2cad719ac421fae2b1e736ce63dba719c14f59f6))
* protect upload recovery and deployment lifecycle ([16e7dd2](https://github.com/byteplus-sa/ark-mcp/commit/16e7dd25a15ebc2f80be5763be7092e5eb828081))
* QA review findings — cost model, tests, docs ([63d971e](https://github.com/byteplus-sa/ark-mcp/commit/63d971ed35c82b3b9ca4c99030d46cb828ba15b8))
* reconcile background tasks with FastMCP 4 ([653ce76](https://github.com/byteplus-sa/ark-mcp/commit/653ce76f35d3257c40d4c522053deaa0fbd71a5c))
* recover from a missing env file and finish the default-path sweep ([c212898](https://github.com/byteplus-sa/ark-mcp/commit/c212898cf5da2b0417588f3003d031d622ac41af))
* reject draft=false with draft_task_id and parse ISO created_at ([dfd231e](https://github.com/byteplus-sa/ark-mcp/commit/dfd231ef4a621b3c07138bace2a85ad2af920056))
* remove hostname/IP leakage from SSRF validation logs ([5c88027](https://github.com/byteplus-sa/ark-mcp/commit/5c88027c5cc3370a81e20a2a8d14c52030ec6a78))
* remove nonexistent seedance_2_5_get_task from skill docs ([ec926d5](https://github.com/byteplus-sa/ark-mcp/commit/ec926d5f6cd2daab215afe57c4b59384842abc9b))
* replace assert with guard clauses + document media_upload tool ([ea76ae0](https://github.com/byteplus-sa/ark-mcp/commit/ea76ae05a05e276d018d5f7a1b69f7f23bdfee22))
* replace asserts in shipped code paths with real control flow ([0c8d5f4](https://github.com/byteplus-sa/ark-mcp/commit/0c8d5f4e88c3d24ada231fe9ea90a92a9032cbcf))
* report process-local background jobs and document shared loopback server ([3dec75f](https://github.com/byteplus-sa/ark-mcp/commit/3dec75ff7072ae9730dcb6a4890b048ff6512892))
* resolve round 2 review findings — grammar artifact and stale docs ([ea4b26c](https://github.com/byteplus-sa/ark-mcp/commit/ea4b26cf3b5580551e3718b3af8c090decb2a52a))
* restore turbo as default understanding model, keep evolving as recognized Pro option ([7651648](https://github.com/byteplus-sa/ark-mcp/commit/765164826d9aecbe075990b0d450d64e7ae048ab))
* restore turbo as default understanding model, keep evolving as recognized Pro option ([4002187](https://github.com/byteplus-sa/ark-mcp/commit/4002187b4da5a008d4cf64dea80d7802955013f9))
* review findings from [#64](https://github.com/byteplus-sa/ark-mcp/issues/64)/[#65](https://github.com/byteplus-sa/ark-mcp/issues/65), plus env-file recovery ([cefe3e3](https://github.com/byteplus-sa/ark-mcp/commit/cefe3e3f9632a78b174482b0d60b457769399fca))
* sanitize invalid task response metadata ([8969693](https://github.com/byteplus-sa/ark-mcp/commit/896969349d3dc5ed80a2becd6e3234be84254518))
* sanitize UrlValidationError in AsrAudioInput validator ([050acf3](https://github.com/byteplus-sa/ark-mcp/commit/050acf38c4699ae7c93f12048cd789d3f6b02e82))
* scope tiktokcdn trust to OmniHuman and close review gaps ([f31330b](https://github.com/byteplus-sa/ark-mcp/commit/f31330bd26df23b05340ebcab0a741065a2b5495))
* secure and validate background task execution ([62a7078](https://github.com/byteplus-sa/ark-mcp/commit/62a707845082e14b2a23d52cb35f4c77ecdf32f1))
* **seed-audio:** use nested audio_config and watermark in provider request ([#7](https://github.com/byteplus-sa/ark-mcp/issues/7)) ([9968c2d](https://github.com/byteplus-sa/ark-mcp/commit/9968c2df5c89bfdac16940668f2cf18f0a4e2773))
* Seedance schema and content format, add live smoke test ([68a3ea5](https://github.com/byteplus-sa/ark-mcp/commit/68a3ea5d7dc3102320093215483311ba5ec645f8))
* **seedance:** use documented omni_reference_task_type values ([ae985ba](https://github.com/byteplus-sa/ark-mcp/commit/ae985ba4392cb48044685822a160498d52ab657b))
* standardize Seedance prompt limit to 1-32,000 characters ([19efd72](https://github.com/byteplus-sa/ark-mcp/commit/19efd7235b225b836d52ba2f1502e7c6db9fa8bc))
* standardize Seedance prompt limit to 1-32,000 characters ([8a7fe5c](https://github.com/byteplus-sa/ark-mcp/commit/8a7fe5cfc2a4cb2892d36006693a2b204251ff72))
* strip ratio for video extension tasks to prevent InvalidParameter.TaskTypeConstraint ([#28](https://github.com/byteplus-sa/ark-mcp/issues/28)) ([e5c2db2](https://github.com/byteplus-sa/ark-mcp/commit/e5c2db21d9c7f586ee3eed1992f88e404cd01e71))
* **stt:** catch TOS upload ProviderError in create_task + add missing tests ([d6e575b](https://github.com/byteplus-sa/ark-mcp/commit/d6e575bd9532913f02d7a895948ccb0e6c45a970))
* **stt:** remove stale doc notice and clean up LAS gateway boilerplate ([3c8060c](https://github.com/byteplus-sa/ark-mcp/commit/3c8060c2ef82c80e308cc0968fb4b261277e167a))
* surface the real reason when OmniHuman tasks fail after submission ([9ed9e04](https://github.com/byteplus-sa/ark-mcp/commit/9ed9e04f22cfa9f19d4a8b38a7a7894ef7e8f2cd))
* surface the real reason when OmniHuman tasks fail after submission ([9640ef7](https://github.com/byteplus-sa/ark-mcp/commit/9640ef79ae2cf9baf6fdca31d170a6a83e15ae95))
* timeout retryability, variation deadlines, download retries, persistence fallbacks ([5bd0821](https://github.com/byteplus-sa/ark-mcp/commit/5bd0821804e69f59b476fba7955968ea534ddb35))
* unblock parallel generation and reconcile upload limits ([675d20b](https://github.com/byteplus-sa/ark-mcp/commit/675d20b77ba74444aa13dede30efced79b692736))
* unblock parallel generation and reconcile upload limits ([dae1cb1](https://github.com/byteplus-sa/ark-mcp/commit/dae1cb19006e9d19667831bfd1275d1e304606d3))
* update docs, skills, and add S3 billed_provider_slot test per PR review ([583bc8e](https://github.com/byteplus-sa/ark-mcp/commit/583bc8e3573ff010f6d0bdd7c9f06fb6b78acd3a))
* use exception type name instead of str(result) in variation error log ([c6ec23c](https://github.com/byteplus-sa/ark-mcp/commit/c6ec23cccdb1ae3324bd37441611ebbfadff484d))
* validate WAV audio duration in base64 preflight ([#25](https://github.com/byteplus-sa/ark-mcp/issues/25)) ([ec1a4c7](https://github.com/byteplus-sa/ark-mcp/commit/ec1a4c711f2399d3a6d976de0e59313faa2cbe61))


### Dependencies

* complete FastMCP 4 migration ([054da44](https://github.com/byteplus-sa/ark-mcp/commit/054da44192ecf1350e71be13c2c8c3f9fdf9d752))
* **deps-dev:** update uv-build requirement ([23ff35f](https://github.com/byteplus-sa/ark-mcp/commit/23ff35f924cf84b8aa7ee543fc164e42b94950fb))
* **deps:** update fastmcp requirement from &lt;4.0,&gt;=3.4.4 to &gt;=3.4.4,&lt;5.0 ([aa00d5e](https://github.com/byteplus-sa/ark-mcp/commit/aa00d5ee7aa5d689e5923eee71b9e45474203284))


### Documentation

* add API keys guide for ModelArk, Seed Audio, LAS, and TOS ([#4](https://github.com/byteplus-sa/ark-mcp/issues/4)) ([3d7bd75](https://github.com/byteplus-sa/ark-mcp/commit/3d7bd75a7e2d6e1026cbc841618b5a004226fe96))
* add multi-generation mechanisms documentation ([bbe0493](https://github.com/byteplus-sa/ark-mcp/commit/bbe049365584fe765119fec404f3651b9c82a6a7))
* add operational docs, sync agent config, and expand client guides ([5850479](https://github.com/byteplus-sa/ark-mcp/commit/5850479c8a86724b8659c306fe7fe8b575687923))
* add supported input modalities table to README ([0af2a19](https://github.com/byteplus-sa/ark-mcp/commit/0af2a195cfd03c711c2c4d8e82ed27c1a608cd12))
* add tool contract rules for MCP client usability ([472839a](https://github.com/byteplus-sa/ark-mcp/commit/472839ab334be18a2271e7ad9f168694281bc48f))
* add tool contract rules to AGENTS.md and tools.md ([00fedc6](https://github.com/byteplus-sa/ark-mcp/commit/00fedc648debff2f3cdf5eaf2fccc2b9761ede99))
* add use cases, integration guide, API reference, and update README ([73511ae](https://github.com/byteplus-sa/ark-mcp/commit/73511ae4dc7aa0a017b3bb0361ae7eafd009ecd4))
* align Ark MCP skill with background jobs ([fdb72fa](https://github.com/byteplus-sa/ark-mcp/commit/fdb72fa104d3d7be2dc326318e898a1ca1ddbd2f))
* align FastMCP composition guidance with v4 ([af6a16f](https://github.com/byteplus-sa/ark-mcp/commit/af6a16f0c73936894c90394d9c5e0f69974188f1))
* align MediaKit async contract ([c476a3f](https://github.com/byteplus-sa/ark-mcp/commit/c476a3fd0e480643ecad07e077ae4dbe04dad17d))
* align persist_output expiry wording with source_url description ([e4c4ed7](https://github.com/byteplus-sa/ark-mcp/commit/e4c4ed75a96821be6113618792f53a5619c843f8))
* align plan open question with the shipped paging behavior ([5a50cf2](https://github.com/byteplus-sa/ark-mcp/commit/5a50cf25b43e1435799f5d7569ad93b9ba5871ae))
* align skill and plan with local concurrency semantics ([8df4aea](https://github.com/byteplus-sa/ark-mcp/commit/8df4aea5c2a1a31072137f89ccd1545bee97941b))
* align task retrieval with FastMCP 4 ([c10c287](https://github.com/byteplus-sa/ark-mcp/commit/c10c287d42d7f6ab33d1a786b4ff8684f0e1920c))
* clarify background task workflows ([46bdf38](https://github.com/byteplus-sa/ark-mcp/commit/46bdf38045bc9208e2cc3016fffc2a5f671804d9))
* clarify provider task IDs in skill guide ([88c2386](https://github.com/byteplus-sa/ark-mcp/commit/88c2386ca769ce00e50034c97d05e2349abd4463))
* clarify task identifiers and STT execution ([cb9a216](https://github.com/byteplus-sa/ark-mcp/commit/cb9a2168bf89483a0088cc972e6b5d52a0e23087))
* clarify understanding default model and thinking opt-in ([d2e433f](https://github.com/byteplus-sa/ark-mcp/commit/d2e433f7e40180152af7ceef6248f3875d989151))
* correct Seedance 2.5 task type guidance ([e8c9a74](https://github.com/byteplus-sa/ark-mcp/commit/e8c9a74bf67206580a3c497407e72083262a04cb))
* correct Seedance 2.5 task type guidance ([0d80de1](https://github.com/byteplus-sa/ark-mcp/commit/0d80de115829dd4881249a417b213876b3606220))
* default long-running work to the ordinary ark_job_* path ([d8b8f3a](https://github.com/byteplus-sa/ark-mcp/commit/d8b8f3af23c57f6703b74acd1749222f73e3704f))
* default long-running work to the ordinary ark_job_* path ([c96f41c](https://github.com/byteplus-sa/ark-mcp/commit/c96f41c740fb5df85923e8643a413a46ccacacbe))
* document ergonomics changes across docs, README, skill, and plan ([1055b0b](https://github.com/byteplus-sa/ark-mcp/commit/1055b0b2f8394b8d26325852e3f544c5bae42f40))
* document Seed Speech ASR 20000003 silent-audio error in modelark-mcp skill ([42ef79d](https://github.com/byteplus-sa/ark-mcp/commit/42ef79dc18cee4358f6b9d1a2c9ed06ad3fba3eb))
* document unified Seedream and Seed Audio tools ([1fe54d1](https://github.com/byteplus-sa/ark-mcp/commit/1fe54d1a34625d61b7220b64ce36d042c5508525))
* list Seedance 2.5 Premium in seedance_get_task and list_tasks field descriptions ([fbe7ed9](https://github.com/byteplus-sa/ark-mcp/commit/fbe7ed9a7bf987dc3d494e3a9b85a13eea7f87e7))
* merge ark-director skill prose into server skill copy ([dbdd7bf](https://github.com/byteplus-sa/ark-mcp/commit/dbdd7bf353a5d985a80c6c7534c30151825f73b8))
* merge ark-director skill prose into server skill copy ([143ae33](https://github.com/byteplus-sa/ark-mcp/commit/143ae339263fa88102996bdc449dfa2fcad35f6b))
* merge modelark-mcp skill with full parameter tables, examples, and new features ([0260f7f](https://github.com/byteplus-sa/ark-mcp/commit/0260f7fdbb96ae3450d6743ce41caa843147bbe0))
* move shipped plan decisions into specs and docs ([71e54d6](https://github.com/byteplus-sa/ark-mcp/commit/71e54d65e6f9f97a2fc04034118cc734217480ee))
* note video-reference hosting limit + plan TOS upload feature ([8cd0189](https://github.com/byteplus-sa/ark-mcp/commit/8cd0189eea610efe7a589f5872d58feab9665b72))
* order the empty-targets diagnosis by actual likelihood ([be4f495](https://github.com/byteplus-sa/ark-mcp/commit/be4f495bcabeb51ecd3f4221f026feca698a416f))
* order the empty-targets diagnosis by actual likelihood ([2f9979d](https://github.com/byteplus-sa/ark-mcp/commit/2f9979d8ffb014f40ef1ab13bf339b13f8c11d6f))
* release 0.2.0 with migration guide and restructured skill ([521e0cb](https://github.com/byteplus-sa/ark-mcp/commit/521e0cbccd4f4bacdf3e1f11cec764b69ebbecc9))
* remove final FastMCP 3 compatibility guidance ([e72dba8](https://github.com/byteplus-sa/ark-mcp/commit/e72dba8e20b7f505cbdd822eec034c61ee8062db))
* slim the ark-mcp skill and move detail into references ([ff7eb82](https://github.com/byteplus-sa/ark-mcp/commit/ff7eb82dd7f83962e3210a57d4cd33a9d9d7fedd))
* sync ark-mcp skill copy with workspace guidance ([1ac9f72](https://github.com/byteplus-sa/ark-mcp/commit/1ac9f723f6bdf0f7ca61e0b96cb6b4939a3b4d31))
* sync modelark-mcp skill with transcode and presign patterns ([02ed56b](https://github.com/byteplus-sa/ark-mcp/commit/02ed56b0762e946e7496f293f8110589cb134fe4))
* **tools:** add actual model IDs to parameter descriptions and SKILL.md ([6794e5c](https://github.com/byteplus-sa/ark-mcp/commit/6794e5c8ac5e7eb0df5ae6cfa0032fe4923b037c))
* **tools:** add parameter descriptions to all tool input models ([a80065a](https://github.com/byteplus-sa/ark-mcp/commit/a80065a6de436b0ea427ce33a3c2f55a7924b6f1))
* update AGENTS.md and modelark-mcp skill for the latest MCP ([#46](https://github.com/byteplus-sa/ark-mcp/issues/46)) ([0e3e578](https://github.com/byteplus-sa/ark-mcp/commit/0e3e57851c94545f5046f19dadbd096dd0cd85ea))
* update modelark-mcp skill with Seedance 2.5 and seed_understand tools ([3417dff](https://github.com/byteplus-sa/ark-mcp/commit/3417dffe2b180a3fb84f745a6e5d09a729dc2130))


### Code Refactoring

* rename modelark-mcp server and skill to ark-mcp ([da75d1a](https://github.com/byteplus-sa/ark-mcp/commit/da75d1a1c01e7b5db747d87264c4949480542abc))

## Changelog

Release Please maintains this history through reviewed release pull requests.
