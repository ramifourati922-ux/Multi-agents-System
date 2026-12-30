"""Fixed texts of the report, by language."""

from core.models import Language

LABELS: dict[Language, dict[str, str]] = {
    "en": {
        "executive_summary": "Executive summary", "context": "Context",
        "market_size": "Market size and growth", "segments": "Customer segments",
        "competition": "Competition", "pricing": "Pricing", "regulation": "Regulation",
        "trends": "Trends", "opportunities_risks": "Opportunities and risks",
        "recommendations": "Recommendations", "methodology": "Methodology and limits",
        "sources": "Sources", "calculations": "Calculations and assumptions",
        "no_data": "No verified information was found for this section.",
        "from_notes": "This section lists the verified facts as collected, because it could not "
                      "be written.",
        "generated": "Generated on {date} by an AI research system. Check the sources before "
                     "making a decision.",
        "method": "The system ran {searches} new web searches, read {pages} pages and kept "
                  "{notes} notes, each with an exact quote found on its page. {rejected} notes "
                  "were rejected because the quote or the figure was not on the page.",
        "check": "A fact-checker reviewed {checked} claims in {rounds} pass(es) and {removed} "
                 "claims that stayed unsupported were removed. This check is automatic and can "
                 "miss errors.",
        "check_skipped": "The fact-check could not be completed ({reason}): some claims were only "
                         "checked by the automatic comparison of figures.",
        "tiers": "Cited sources: {official} official, {media} media or research firms, {other} "
                 "other.",
        "stale": "{count} cited facts are more than {years} years old.",
        "injections": "{count} passages that tried to give orders to the system were ignored.",
        "stopped": "A limit of the run was reached: {reason}.",
        "not_written": "The section “{section}” could not be written: it "
                       "lists the collected facts.",
        "failed_researcher": "The web research was not completed.",
        "failed_analyst": "The analysis was not completed: tables, calculations, charts or "
                          "frameworks are missing.",
        "failed_writer": "The writing was not completed.",
        "failed_critic": "The fact-check was not completed.",
        "missing": "What is missing", "contradictions": "Sources that disagree",
        "from": "from", "assumption": "assumption", "quote": "Quote",
        "strengths": "Strengths", "weaknesses": "Weaknesses", "opportunities": "Opportunities",
        "threats": "Threats", "political": "Political", "economic": "Economic",
        "social": "Social", "technological": "Technological", "environmental": "Environmental",
        "legal": "Legal", "rivalry": "Rivalry", "new_entrants": "New entrants",
        "substitutes": "Substitutes", "buyers": "Buyer power", "suppliers": "Supplier power",
        "swot": "SWOT analysis", "pestel": "PESTEL analysis", "porter": "Porter's five forces",
    },
    "fr": {
        "executive_summary": "Résumé exécutif", "context": "Contexte",
        "market_size": "Taille et croissance du marché", "segments": "Segments de clientèle",
        "competition": "Concurrence", "pricing": "Prix", "regulation": "Réglementation",
        "trends": "Tendances", "opportunities_risks": "Opportunités et risques",
        "recommendations": "Recommandations", "methodology": "Méthodologie et limites",
        "sources": "Sources", "calculations": "Calculs et hypothèses",
        "no_data": "Aucune information vérifiée n'a été trouvée pour cette section.",
        "from_notes": "Cette section liste les faits vérifiés tels que collectés, car elle n'a "
                      "pas pu être rédigée.",
        "generated": "Généré le {date} par un système de recherche fondé sur l'IA. Vérifiez les "
                     "sources avant toute décision.",
        "method": "Le système a lancé {searches} nouvelles recherches web, lu {pages} pages et "
                  "gardé {notes} notes, chacune avec une citation exacte retrouvée dans sa page. "
                  "{rejected} notes ont été rejetées car la citation ou le chiffre n'y figurait "
                  "pas.",
        "check": "Un vérificateur a contrôlé {checked} affirmations en {rounds} passage(s) et "
                 "{removed} affirmations restées sans preuve ont été supprimées. Ce contrôle est "
                 "automatique et peut laisser passer des erreurs.",
        "check_skipped": "La vérification n'a pas pu être terminée ({reason}) : certaines "
                         "affirmations n'ont eu que le contrôle automatique des chiffres.",
        "tiers": "Sources citées : {official} officielles, {media} médias ou cabinets d'études, "
                 "{other} autres.",
        "stale": "{count} faits cités datent de plus de {years} ans.",
        "injections": "{count} passages qui tentaient de donner des ordres au système ont été "
                      "ignorés.",
        "stopped": "Une limite de l'exécution a été atteinte : {reason}.",
        "not_written": "La section « {section} » n'a pas pu être rédigée : elle liste les faits "
                       "collectés.",
        "failed_researcher": "La recherche web n'a pas été terminée.",
        "failed_analyst": "L'analyse n'a pas été terminée : des tableaux, calculs, graphiques ou "
                          "cadres d'analyse manquent.",
        "failed_writer": "La rédaction n'a pas été terminée.",
        "failed_critic": "La vérification n'a pas été terminée.",
        "missing": "Ce qui manque", "contradictions": "Sources en désaccord",
        "from": "à partir de", "assumption": "hypothèse", "quote": "Citation",
        "strengths": "Forces", "weaknesses": "Faiblesses", "opportunities": "Opportunités",
        "threats": "Menaces", "political": "Politique", "economic": "Économique",
        "social": "Social", "technological": "Technologique", "environmental": "Environnemental",
        "legal": "Légal", "rivalry": "Rivalité", "new_entrants": "Nouveaux entrants",
        "substitutes": "Substituts", "buyers": "Pouvoir des clients",
        "suppliers": "Pouvoir des fournisseurs",
        "swot": "Analyse SWOT", "pestel": "Analyse PESTEL", "porter": "Cinq forces de Porter",
    },
    "ar": {
        "executive_summary": "الملخص التنفيذي", "context": "السياق",
        "market_size": "حجم السوق ونموه", "segments": "شرائح العملاء", "competition": "المنافسة",
        "pricing": "الأسعار", "regulation": "التنظيم القانوني", "trends": "الاتجاهات",
        "opportunities_risks": "الفرص والمخاطر", "recommendations": "التوصيات",
        "methodology": "المنهجية والحدود", "sources": "المصادر",
        "calculations": "الحسابات والافتراضات",
        "no_data": "لم يتم العثور على معلومات موثقة لهذا القسم.",
        "from_notes": "يعرض هذا القسم الحقائق الموثقة كما جُمعت، لأنه تعذرت كتابته.",
        "generated": "أُنشئ في {date} بواسطة نظام بحث يعتمد على الذكاء الاصطناعي. تحقق من المصادر "
                     "قبل اتخاذ أي قرار.",
        "method": "أجرى النظام {searches} عملية بحث جديدة وقرأ {pages} صفحة واحتفظ بـ {notes} "
                  "ملاحظة، لكل منها اقتباس حرفي موجود في صفحتها. رُفضت {rejected} ملاحظة لأن "
                  "الاقتباس أو الرقم غير موجود في الصفحة.",
        "check": "راجع مدقق آلي {checked} ادعاء في {rounds} مراجعة، وحُذف {removed} ادعاء بقي دون "
                 "دليل. هذا التدقيق آلي وقد تفوته أخطاء.",
        "check_skipped": "لم يكتمل التدقيق ({reason}): بعض الادعاءات خضعت لمقارنة الأرقام فقط.",
        "tiers": "المصادر المستشهد بها: {official} رسمية، {media} إعلامية أو مكاتب دراسات، "
                 "{other} أخرى.",
        "stale": "{count} من الحقائق المذكورة يزيد عمرها عن {years} سنوات.",
        "injections": "تم تجاهل {count} من المقاطع التي حاولت إعطاء أوامر للنظام.",
        "stopped": "بلغ التشغيل أحد حدوده: {reason}.",
        "not_written": "تعذرت كتابة قسم «{section}»: يعرض الحقائق كما جُمعت.",
        "failed_researcher": "لم يكتمل البحث على الويب.",
        "failed_analyst": "لم يكتمل التحليل: تنقص جداول أو حسابات أو رسوم بيانية أو أطر تحليل.",
        "failed_writer": "لم تكتمل الكتابة.",
        "failed_critic": "لم يكتمل التدقيق.",
        "missing": "ما ينقص", "contradictions": "مصادر متعارضة",
        "from": "انطلاقا من", "assumption": "افتراض", "quote": "اقتباس",
        "strengths": "نقاط القوة", "weaknesses": "نقاط الضعف", "opportunities": "الفرص",
        "threats": "التهديدات", "political": "سياسي", "economic": "اقتصادي",
        "social": "اجتماعي", "technological": "تكنولوجي", "environmental": "بيئي",
        "legal": "قانوني", "rivalry": "حدة المنافسة", "new_entrants": "الداخلون الجدد",
        "substitutes": "البدائل", "buyers": "قوة المشترين", "suppliers": "قوة الموردين",
        "swot": "تحليل SWOT", "pestel": "تحليل PESTEL", "porter": "قوى بورتر الخمس",
    },
}  # fmt: skip
