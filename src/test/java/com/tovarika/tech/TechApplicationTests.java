package com.tovarika.tech;

import static org.assertj.core.api.Assertions.assertThat;

import com.tovarika.tech.templates.TemplateCategoryView;
import com.tovarika.tech.templates.TemplateService;
import java.nio.file.Files;
import java.nio.file.Path;
import javax.imageio.ImageIO;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.testcontainers.service.connection.ServiceConnection;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.transaction.annotation.Transactional;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.postgresql.PostgreSQLContainer;

@Testcontainers
@SpringBootTest(properties = {
		"spring.docker.compose.enabled=false",
		"tovarika.storage.minio.initialize-bucket=false",
		"tovarika.security.jwt.secret-base64=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
		"tovarika.security.password.breached-check-enabled=false"
})
final class TechApplicationTests {

	@Container
	@ServiceConnection
	static final PostgreSQLContainer postgres = new PostgreSQLContainer("postgres:18-alpine");

	@Autowired
	JdbcClient jdbcClient;

	@Autowired
	TemplateService templates;

	@Test
	void contextLoadsAndLiquibaseMigratesPostgres() {
		var applied = jdbcClient.sql("""
				SELECT COUNT(*)
				FROM databasechangelog
				WHERE id = '000-bootstrap'
				""")
				.query(Integer.class)
				.single();

		assertThat(applied).isEqualTo(1);
	}

	@Test
	@Transactional
	void newCategoriesAcceptFiltersAndAppearOnlyWithVisibleTemplates() {
		assertThat(jdbcClient.sql("SELECT id FROM template_categories WHERE available ORDER BY sort_order")
				.query(String.class).list()).containsSubsequence(
				"cat_universal", "cat_fashion", "cat_shoes", "cat_accessories", "cat_jewelry", "cat_underwear",
				"cat_beauty", "cat_perfume", "cat_health", "cat_supplements",
				"cat_electronics", "cat_appliances", "cat_mobile", "cat_computers",
				"cat_home", "cat_furniture", "cat_kitchen", "cat_textile", "cat_household", "cat_repair", "cat_garden",
				"cat_food", "cat_coffee_tea", "cat_kids", "cat_toys", "cat_baby",
				"cat_sport", "cat_outdoor", "cat_auto", "cat_pets", "cat_stationery", "cat_gifts");

		jdbcClient.sql("UPDATE templates SET hidden = true WHERE category_id = 'cat_shoes'").update();
		assertThat(templates.categories()).extracting(TemplateCategoryView::id).doesNotContain("cat_shoes");
		assertThat(templates.list(null, "cat_shoes", null, false, null, 20).items()).isEmpty();

		jdbcClient.sql("INSERT INTO templates (id, category_id) VALUES ('tpl_test_shoes', 'cat_shoes')").update();
		assertThat(templates.categories()).contains(new TemplateCategoryView("cat_shoes", "Обувь"));
		assertThat(templates.list(null, "cat_shoes", null, false, null, 20).items())
				.extracting(item -> item.id()).containsExactly("tpl_test_shoes");
	}

	@Test
	void configuredFashionReferencesMatchTheirUploadFiles() throws Exception {
		for (var id : java.util.List.of("tpl_fashion_hero", "tpl_fashion_accent")) {
			var template = templates.generationTemplate(id).orElseThrow();
			assertThat(template.hasReference()).isTrue();
			assertThat(template.referenceMediaType()).isEqualTo("image/webp");

			var file = Path.of("assets").resolve(template.referenceStorageKey());
			var image = ImageIO.read(file.toFile());
			assertThat(image).isNotNull();
			assertThat(image.getWidth()).isEqualTo(384);
			assertThat(image.getHeight()).isEqualTo(512);
			assertThat(Files.size(file)).isLessThan(100 * 1024L);
			var dimensions = jdbcClient.sql("SELECT size_bytes, width, height FROM assets WHERE id = :id")
					.param("id", template.referenceAssetId())
					.query((result, row) -> new int[] {
							result.getInt("size_bytes"), result.getInt("width"), result.getInt("height")
					})
					.single();
			assertThat(dimensions).containsExactly((int) Files.size(file), image.getWidth(), image.getHeight());
		}

		assertThat(jdbcClient.sql("SELECT COUNT(*) FROM templates WHERE reference_asset_id IS NOT NULL")
				.query(Integer.class).single()).isGreaterThanOrEqualTo(2);
		assertThat(templates.list(null, "cat_fashion", null, false, null, 20).items())
				.filteredOn(item -> item.referenceAssetId() != null)
				.extracting(item -> item.name())
				.contains("Крупный заголовок и характеристики", "Крупный заголовок и акценты");
		assertThat(jdbcClient.sql("SELECT COUNT(*) FROM template_card_variants WHERE template_id = 'tpl_fashion_accent'")
				.query(Integer.class).single()).isEqualTo(10);
	}

}
