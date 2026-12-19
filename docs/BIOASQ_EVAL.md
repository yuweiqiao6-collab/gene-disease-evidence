# BioASQ 公开段落检索评测

## 这个评测测什么、不测什么

**测**：在公开、专家标注的生物医学语料上，项目自带 BM25 检索器的**段落检索**能力，给出 P@K / MRR@K / nDCG@K 三个标准信息检索指标。这是同行认可、任何人可下载数据复现的数字。

**不测**：
- 不是医学抽取准确率。它不判断"基因在疾病状态下表达是升高还是降低"。
- 不是全库召回率。候选是"专家正例 + 采样负例"构成的受限池，数字是池相对的。
- 不能替代项目里那套需要人工 gold 的基因—疾病评测。两者互补。

## 为什么这个数字可信

1. **数据是专家标注的**：BioASQ 由 21 位生物医学专家标注，4719 个问题，每个带专家选定的相关文献片段。本评测从 `training11b.json`（Zenodo 7655130，CC BY 2.5）筛选基因—疾病主题的问题。
2. **检索器无学习参数**：用的是项目 `src/retrieval.py` 里的确定性 BM25，没有训练权重。因此"数据可能进入 LLM 预训练"的污染风险**不适用于本评测**——BM25 不会背答案。这一点和 LLM 评测完全不同，报告里已明确区分。
3. **全程可复现**：固定随机种子、固定候选池构造规则、记录源文件 SHA256。别人拿到同一数据文件可得到相同数字。
4. **零模型调用、零网络请求**：脚本不调用任何 LLM 或外部接口。

## 候选池构造（重要，决定了数字怎么解读）

- **正例**：BioASQ 专家为该问题挑选的片段。为保持候选池平衡，正例上限设为池大小的 60%。
- **负例**：从**其他问题**的专家片段中按固定种子采样，并过滤掉与当前问题词元重叠过高的片段（避免把真正相关的片段当成负例）。
- **平衡约束**：每个查询至少 2 个正例、5 个负例，否则跳过，避免破坏指标。

因此负例相对"容易"（来自不同疾病主题、词汇重叠低）。**P@5 偏高是这一构造的预期结果**，它反映的是"在受控候选池里的区分能力"，不能等同于在真实全库检索中的难度。报告中的 `scope_note` 已写明这一点。

## 如何运行

```bash
# 1) 下载数据（37 MB，Zenodo，CC BY 2.5）
curl -L -A "Mozilla/5.0" -o training11b.json \
  https://zenodo.org/api/records/7655130/files/training11b.json/content

# 脚本用括号匹配读取完整的 question 对象；若下载中断得到文件前缀，
# 只要末尾是截断的片段，前面的完整问题仍可用。report.json 会记录
# 实际源文件的 SHA256 与解析出的问题数，确保结果可复现、可追溯。

# 2) 运行评测（输出到新目录，不会覆盖）
python scripts/bioasq_retrieval_eval.py \
  --data training11b.json \
  --output results_bioasq_$(date +%Y%m%d) \
  --max-queries 60 --pool-size 50 --ks 5 10

# 只想生成冻结评测集、不打分：加 --benchmark-only
```

输出：
- `benchmark.json`：冻结的评测集（查询、候选池、标签、源文件哈希）。
- `report.json`：汇总指标 + 逐查询明细 + 局限声明。

## 数据引用

> Anastasia Krithara, Anastasios Nentidis, Konstantinos Bougiatiotis, Georgios Paliouras.
> BioASQ-QA: A manually curated corpus for Biomedical Question Answering.
> bioRxiv 2022.12.14.520213; doi: 10.1101/2022.12.14.520213

数据许可 CC BY 2.5；本评测脚本仅读取数据、不随仓库分发完整的原始数据文件。

仓库内 `tests/fixtures/bioasq_mini.json` 是从上述数据抽取的迷你测试夹具（含少量专家片段，同样 CC BY 2.5，署名如上），仅用于单元测试，不代表评测结果。
