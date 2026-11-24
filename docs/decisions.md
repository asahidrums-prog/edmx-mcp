# SPEC.md 論点の決定記録

| # | 論点 | 決定 | 日付 |
|---|---|---|---|
| 1 | 登録・更新・削除可否の置き場所 | EntitySet に label と flags を追加（V2: sap:creatable 等 / V4: Capabilities.*Restrictions を変換） | 2026-11-17 |
| 2 | 評価（発表用）の比較条件 | 検討対象外。SPEC §12（評価方法）は今回の仕様検討では扱わない | 2026-11-17 |
| 3 | 1ファイルに複数 Schema | 全 Schema をまとめて読む。Service.namespaces: list[str]、型は名前空間なしの名前で管理、衝突時は警告ログ | 2026-11-17 |
| 4 | V4 ラベルの読み取り範囲 | 外部 Annotations とインライン Annotation の両方。語彙名は edmx:Reference/Include の Alias から解決 | 2026-11-17 |
| 5 | ComplexType / EnumType | 中身も照会できる。get_entity で ComplexType も指定可能、EnumType は値一覧を返す（V4 を主に使いたいため） | 2026-11-17 |
| 6 | V2/V4 の実装順 | V4 を先に（Phase 1 = V4 パーサー）、V2 は Phase 3 へ | 2026-11-17 |
| 7 | 同名操作（オーバーロード）と Bound Action | operations: dict[str, list[Operation]]。get_operation は全バリエーションを返し、Bound なら紐づくエンティティ（binding parameter の型）も返す | 2026-11-17 |
| 8 | $filter の検証範囲 | 簡易検証。文字列リテラル・演算子・関数名を除いた識別子を項目名とみなして検証（正規表現） | 2026-11-17 |
| 9 | build_odata_query のオプション | select/filter/expand/top に加え orderby/skip/count を追加。V4 のネスト expand（展開先の $select 等）に対応し、展開先の項目名も検証 | 2026-11-17 |
| 10 | search の一致と並び順 | 大文字小文字無視の部分一致。名前完全一致 > 前方一致 > 部分一致 > ラベル一致 の順に並べ、limit で切った場合も総数（total）を返す | 2026-11-17 |
| 11 | 出力が大きすぎる場合 | 一覧系は上限（例 100 件）で切り、truncated・総数を返す。offset 引数で続きを取得可能 | 2026-11-17 |
| 12 | 1つの EntityType を複数 EntitySet が使う場合 | entity_sets をリストで返す。EntitySet 名で引いた場合はそれを先頭に置く | 2026-11-17 |
| 13 | ファイル差し替え・壊れたファイル | 呼び出しごとに mtime を確認し、変わっていれば再解析。壊れたファイルは list_services に error 付きで表示し、他のサービスは動かす | 2026-11-17 |
| 14 | 同名の .edmx と .xml | .edmx を優先し .xml は無視。警告ログと list_services に注記 | 2026-11-17 |
