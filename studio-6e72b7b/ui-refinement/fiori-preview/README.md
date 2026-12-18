# SAP Fiori esintili Workspace önizlemesi

Bu tasarım alternatifi, Workspace'in mevcut iki kolonlu yerleşimini kullanıyor. Koyu mavi yüzeyler, belirgin alan sınırları, birincil ve ikincil düğmeler arasındaki görsel fark ve metinle desteklenen durum renkleri SAP Fiori tasarım ilkelerinden esinleniyor. ASRLab markası, mevcut Canvas ofisi, proje paneli ve iş akışı tablosu bu önizlemede kullanılıyor. Tasarım ayrı bir CSS katmanında hazırlanmıştır. [SAP Fiori erişilebilirlik rehberi](https://experience.sap.com/wp-content/uploads/files/guidelines/Uploads/Accessibility/AccessibilityDesignToolsDocumentation.pdf#page=87)

| Görünüm | Önizleme |
| --- | --- |
| Masaüstü, 1600×900 ve %100 | [Workspace](screenshots/fiori-1600x900-100.png) |
| Kompakt masaüstü, 1280×720 ve %125 | [Workspace](screenshots/fiori-1280x720-125.png) |
| İş akışı tablosu | [İş akışı](screenshots/fiori-workflow-1280x720-125.png) |

Aynı mevcut salt okunur proje görüntüsü kullanıldı. Chrome'daki 12 çözünürlük ve yakınlaştırma kombinasyonu geçti. Canlı panel ve entegrasyon adayı dosyaları yerinde kaldı. [Tarayıcı kaydı](browser-verification.json)

```sh
/home/matisse/.local/share/asrlab-openclaw/node/bin/node ui-refinement/check-layout.mjs --fiori-review
```
